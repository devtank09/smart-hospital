"""Operations Agent (AG-7, docs/05 §2, §3.5). Autonomy L1 (advisory only).

Parallel fan-out: get_occupancy ∥ get_waiting_times ∥ get_stock_alerts ∥ query_metrics(allow-listed ids) →
deterministic aggregation into figures that each carry a ``source`` (tool or query id) → surge rules
(occupancy > 85% or wait p50 > 45 min) → the LLM writes the headline/narrative ONLY from those figures and every
number it writes must exist in them (else a deterministic text is used). Individual tool failures are tolerated.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, Field
from sh_agents.base import AgentDeps, BaseAgent
from sh_agents.models import AgentRequest, AgentResponse

log = logging.getLogger(__name__)

SYSTEM_BRIEF = (
    "You write a short daily operations brief for hospital administrators. Use ONLY the figures in "
    "data.figures and the warnings in data.warnings; copy numbers exactly as given (no arithmetic, no new "
    "numbers). Return a one-line headline and a narrative of at most 120 words. Figures marked unavailable "
    "must be described as unavailable. No patient-level details."
)

METRIC_QUERIES = ["bookings_by_channel_24h", "noshow_rate_7d", "lab_turnaround_24h"]  # named KQL allow-list
OCCUPANCY_SURGE = 0.85
WAIT_P50_SURGE_MIN = 45
_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


class OpsFigure(BaseModel):
    label: str
    value: float | int | str | None
    source: str


class OpsSection(BaseModel):
    title: str
    figures: list[OpsFigure] = Field(default_factory=list)


class OpsBrief(BaseModel):
    """docs/05 §6.2 Ops brief contract."""

    headline: str
    sections: list[OpsSection] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class OpsNarrative(BaseModel):
    headline: str
    narrative: str = ""


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _as_list(x: Any, *keys: str) -> list[Any]:
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for k in keys:
            if isinstance(x.get(k), list):
                return x[k]
    return []


def _unavailable(label: str, source: str) -> OpsFigure:
    return OpsFigure(label=label, value=None, source=f"{source} (unavailable)")


def aggregate(occ: Any, waits: Any, stock: Any, metrics: dict[str, Any]) -> tuple[list[OpsSection], dict[str, float]]:
    """Deterministic aggregation. Returns sections + key numbers used by the surge rules."""
    key: dict[str, float] = {}
    # occupancy
    s_occ = OpsSection(title="Bed occupancy")
    if isinstance(occ, Exception) or occ is None:
        s_occ.figures.append(_unavailable("Overall occupancy", "get_occupancy"))
    else:
        wards = _as_list(occ, "wards", "items")
        occupied = sum(_num(w.get("occupied")) or 0 for w in wards)
        total = sum(_num(w.get("total") or w.get("beds")) or 0 for w in wards)
        overall = _num(occ.get("overall_ratio")) if isinstance(occ, dict) else None
        if overall is None and total:
            overall = occupied / total
        if overall is None and wards:
            ratios = [r for w in wards if (r := _num(w.get("ratio"))) is not None]
            overall = sum(ratios) / len(ratios) if ratios else None
        if overall is not None:
            key["occupancy"] = round(overall, 2)
            s_occ.figures.append(OpsFigure(label="Overall occupancy ratio", value=round(overall, 2),
                                           source="get_occupancy"))
        for w in wards:
            r = _num(w.get("ratio"))
            if r is None and _num(w.get("total")):
                r = (_num(w.get("occupied")) or 0) / float(w["total"])
            if r is not None:
                s_occ.figures.append(OpsFigure(label=f"Ward {w.get('ward') or w.get('name') or w.get('id')} "
                                                     "occupancy ratio", value=round(r, 2), source="get_occupancy"))
    # waits
    s_wait = OpsSection(title="Waiting times and no-shows")
    if isinstance(waits, Exception) or waits is None:
        s_wait.figures.append(_unavailable("Wait p50 (min)", "get_waiting_times"))
    else:
        depts = _as_list(waits, "departments", "items")
        overall_p50 = _num(waits.get("wait_p50_min")) if isinstance(waits, dict) else None
        p50s = [(d.get("department_code") or d.get("department"), v) for d in depts
                if (v := _num(d.get("wait_p50_min") or d.get("p50_min"))) is not None]
        worst = max((v for _, v in p50s), default=None)
        if overall_p50 is not None:
            s_wait.figures.append(OpsFigure(label="Overall wait p50 (min)", value=overall_p50,
                                            source="get_waiting_times"))
        for code, v in p50s:
            s_wait.figures.append(OpsFigure(label=f"{code} wait p50 (min)", value=v, source="get_waiting_times"))
        for d in depts:
            if (ns := _num(d.get("no_show_rate"))) is not None:
                s_wait.figures.append(OpsFigure(label=f"{d.get('department_code') or d.get('department')} "
                                                      "no-show rate", value=ns, source="get_waiting_times"))
        candidates = [v for v in (overall_p50, worst) if v is not None]
        if candidates:
            key["wait_p50_max"] = max(candidates)
    # stock
    s_stock = OpsSection(title="Pharmacy stock")
    if isinstance(stock, Exception) or stock is None:
        s_stock.figures.append(_unavailable("Drugs below reorder level", "get_stock_alerts"))
    else:
        items = _as_list(stock, "items", "alerts")
        key["stock_alerts"] = len(items)
        s_stock.figures.append(OpsFigure(label="Drugs below reorder level", value=len(items),
                                         source="get_stock_alerts"))
        for it in items[:5]:
            s_stock.figures.append(OpsFigure(label=f"{it.get('name') or it.get('drug_id')} stock quantity",
                                             value=_num(it.get("quantity")), source="get_stock_alerts"))
    # metrics (named KQL queries)
    s_met = OpsSection(title="Platform metrics")
    for qid in METRIC_QUERIES:
        res = metrics.get(qid)
        if isinstance(res, Exception) or res is None:
            s_met.figures.append(_unavailable(qid, f"query_metrics:{qid}"))
            continue
        rows = _as_list(res, "rows", "items")
        value = _num(res.get("value")) if isinstance(res, dict) else None
        if value is not None:
            s_met.figures.append(OpsFigure(label=qid, value=value, source=f"query_metrics:{qid}"))
        for row in rows[:6]:
            if not isinstance(row, dict):
                continue
            label = next((str(v) for v in row.values() if isinstance(v, str)), qid)
            val = next((v for v in row.values() if isinstance(v, int | float) and not isinstance(v, bool)), None)
            s_met.figures.append(OpsFigure(label=f"{qid}: {label}", value=val, source=f"query_metrics:{qid}"))
        if value is None and not rows:
            s_met.figures.append(OpsFigure(label=qid, value=None, source=f"query_metrics:{qid}"))
    return [s_occ, s_wait, s_stock, s_met], key


def surge_warnings(key: dict[str, float]) -> list[str]:
    w = []
    if key.get("occupancy", 0) > OCCUPANCY_SURGE:
        w.append(f"SURGE: bed occupancy {key['occupancy']} is above the {OCCUPANCY_SURGE} threshold.")
    if key.get("wait_p50_max", 0) > WAIT_P50_SURGE_MIN:
        w.append(f"SURGE: wait p50 {key['wait_p50_max']:g} min is above the {WAIT_P50_SURGE_MIN} min threshold.")
    if key.get("stock_alerts", 0) > 0:
        w.append(f"{int(key['stock_alerts'])} drug(s) below reorder level.")
    return w


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def allowed_numbers(sections: list[OpsSection], warnings: list[str]) -> set[Decimal]:
    out: set[Decimal] = {Decimal(str(OCCUPANCY_SURGE)), Decimal(85), Decimal(WAIT_P50_SURGE_MIN)}
    for s in sections:
        for f in s.figures:
            if isinstance(f.value, int | float):
                d = _dec(f.value)
                if d is not None:
                    out.add(d)
                    if abs(f.value) <= 1:  # ratios may be written as percentages
                        out.add((d * 100).quantize(Decimal("1")))
                        out.add((d * 100).normalize())
            out.update(d for m in _NUMBER.findall(f.label) if (d := _dec(m)) is not None)
    for w in warnings:
        out.update(d for m in _NUMBER.findall(w) if (d := _dec(m)) is not None)
    return out


def ungrounded(text: str, allowed: set[Decimal]) -> list[str]:
    return [m for m in _NUMBER.findall(text or "") if _dec(m) not in allowed]


def deterministic_text(key: dict[str, float], warnings: list[str]) -> OpsNarrative:
    head = "Surge warning" if any(w.startswith("SURGE") for w in warnings) else "Operations normal"
    parts = []
    if "occupancy" in key:
        parts.append(f"bed occupancy ratio {key['occupancy']}")
    if "wait_p50_max" in key:
        parts.append(f"highest wait p50 {key['wait_p50_max']:g} min")
    if "stock_alerts" in key:
        parts.append(f"{int(key['stock_alerts'])} drug(s) below reorder level")
    narrative = ("Today: " + "; ".join(parts) + "." if parts else "Operational data is currently unavailable.")
    if warnings:
        narrative += " " + " ".join(warnings)
    return OpsNarrative(headline=head, narrative=narrative)


class OperationsAgent(BaseAgent):
    name = "operations"
    allowed_tools = {"query_metrics", "get_occupancy", "get_waiting_times", "get_stock_alerts"}

    async def handle(self, req: AgentRequest, deps: AgentDeps) -> AgentResponse:
        day = str(req.context.get("date") or date.today().isoformat())
        calls = [deps.tools.call("get_occupancy"), deps.tools.call("get_waiting_times", date=day),
                 deps.tools.call("get_stock_alerts")]
        calls += [deps.tools.call("query_metrics", query_id=q, timespan="P1D" if q.endswith("24h") else "P7D")
                  for q in METRIC_QUERIES]
        results = await asyncio.gather(*calls, return_exceptions=True)
        for r in results:
            if isinstance(r, Exception):
                log.warning("operations.source_unavailable", extra={"error_code": getattr(r, "code", type(r).__name__)})
        occ, waits, stock, *mets = results
        sections, key = aggregate(occ, waits, stock, dict(zip(METRIC_QUERIES, mets, strict=True)))
        warnings = surge_warnings(key)
        figures = [f.model_dump() for s in sections for f in s.figures]
        allowed = allowed_numbers(sections, warnings)
        fallback = False
        try:
            nar = await deps.llm.structured(self.name, SYSTEM_BRIEF, req.message or "Write today's ops brief.",
                                            OpsNarrative, data={"date": day, "figures": figures,
                                                                "warnings": warnings})
            assert isinstance(nar, OpsNarrative)
            if ungrounded(nar.headline + " " + nar.narrative, allowed) or not nar.headline:
                log.warning("operations.ungrounded_narrative")
                raise ValueError("ungrounded")
        except Exception as e:  # noqa: BLE001 — deterministic narrative
            log.warning("operations.template_fallback", extra={"error_code": getattr(e, "code", type(e).__name__)})
            nar, fallback = deterministic_text(key, warnings), True
        brief = OpsBrief(headline=nar.headline, sections=sections, warnings=warnings)
        surge = any(w.startswith("SURGE") for w in warnings)
        return AgentResponse(agent=self.name, status="ok", reply=f"{nar.headline}. {nar.narrative}".strip(),
                             data={**brief.model_dump(), "narrative": nar.narrative, "surge": surge,
                                   "fallback_template": fallback, "date": day})
