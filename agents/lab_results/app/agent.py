"""Lab Results Agent (AG-4, docs/05 §2, §3.4).

- ``CriticalLabValueDetected`` → ``notify_doctor`` FIRST (L3, deterministic, no LLM, idempotency key
  ``critical:<event_id>``), then a patient explanation draft (L2).
- ``LabResultReady`` with ``abnormal`` → plain-language explanation draft → doctor approves release (L2).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field
from sh_agents.base import AgentDeps, BaseAgent
from sh_agents.models import AgentRequest, AgentResponse, ApprovalRequest

log = logging.getLogger(__name__)

SYSTEM_EXPLAIN = (
    "Write a short, plain-language explanation of the lab results in data.results for the PATIENT, to be "
    "reviewed by their doctor before release. Explain what each test measures and whether the value is above "
    "or below the usual range in data.reference_ranges, using ONLY those facts and the guidance passages in "
    "data.guidance. Do NOT diagnose, do NOT name a disease, do NOT suggest medication or doses. End by saying "
    "their doctor will discuss the result with them. Return source_refs (keys of data.sources) you used and "
    "reading_level 'plain'."
)
_DIAGNOSTIC = re.compile(r"\byou have\b|\bdiagnos|\byou (are|were) suffering|\btake \d+\s?mg\b|\bprescrib", re.I)
ABNORMAL_FLAGS = {"low", "high", "critical_low", "critical_high"}


class LabExplanation(BaseModel):
    """docs/05 §6.2 Lab explanation contract."""

    text: str
    reading_level: Literal["plain"] = "plain"
    source_refs: list[str] = Field(default_factory=list)


def _as_list(x: Any, *keys: str) -> list[Any]:
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for k in keys:
            if isinstance(x.get(k), list):
                return x[k]
        return [x] if x.get("test_code") else []
    return []


def template_explanation(results: list[dict[str, Any]], ranges: dict[str, dict[str, Any]]) -> str:
    parts = []
    for r in results:
        rng = ranges.get(str(r.get("test_code")), {})
        flag = str(r.get("flag") or "")
        where = "higher than" if "high" in flag else "lower than" if "low" in flag else "within"
        unit = f" {r.get('unit')}" if r.get("unit") else ""
        usual = f" ({rng.get('low')} to {rng.get('high')}{unit})" if rng.get("low") is not None else ""
        parts.append(f"Your {r.get('test_code')} result is {where} the usual range{usual}.")
    parts.append("A result outside the usual range does not by itself mean something is wrong. "
                 "Your doctor will discuss this result with you.")
    return " ".join(parts)


class LabResultsAgent(BaseAgent):
    name = "lab_results"
    allowed_tools = {"get_result", "get_reference_range", "notify_doctor", "save_explanation_draft"}
    patient_facing = True  # the explanation is for patients (released only after approval)

    async def handle(self, req: AgentRequest, deps: AgentDeps) -> AgentResponse:
        ev = req.event or {}
        etype = ev.get("event_type") or req.intent
        d = {**(ev.get("data") or {}), **req.context}
        order_id = d.get("order_id")
        patient_id = d.get("patient_id") or req.patient_id
        doctor_id = d.get("ordering_doctor_id")
        out_data: dict[str, Any] = {"order_id": order_id}

        if etype == "CriticalLabValueDetected":
            # L3: deterministic critical alert BEFORE anything else (and before any LLM call)
            key = f"critical:{ev.get('event_id') or d.get('alert_id')}"
            res = await deps.tools.call("notify_doctor", alert_id=d.get("alert_id"), doctor_id=doctor_id,
                                        idempotency_key=key)
            out_data.update({"doctor_notified": True, "idempotency_key": key,
                             "notification": res if isinstance(res, dict) else None})
        elif etype == "LabResultReady" and not d.get("abnormal", False):
            return AgentResponse(agent=self.name, status="ok", reply="Result is within normal limits; no action.",
                                 data={**out_data, "explanation_drafted": False})

        if not order_id:
            return AgentResponse(agent=self.name, status="error", error_code="VALIDATION_ERROR",
                                 reply="An order id is required.", data=out_data)
        try:
            return await self._draft(req, deps, order_id, patient_id, out_data)
        except Exception as e:  # noqa: BLE001 — the critical alert must still be reported as sent
            if out_data.get("doctor_notified"):
                log.warning("lab_results.draft_failed", extra={"error_code": getattr(e, "code", type(e).__name__)})
                return AgentResponse(agent=self.name, status="ok", data={**out_data, "explanation_drafted": False},
                                     reply="Critical alert sent to the ordering doctor. The patient explanation "
                                           "draft could not be prepared.")
            raise

    async def _draft(self, req: AgentRequest, deps: AgentDeps, order_id: str, patient_id: Any,
                     out_data: dict[str, Any]) -> AgentResponse:
        raw = await deps.tools.call("get_result", order_id=order_id)
        results = [r for r in _as_list(raw, "results", "items") if isinstance(r, dict)]
        abnormal = [r for r in results if str(r.get("flag") or "") in ABNORMAL_FLAGS] or results
        ranges: dict[str, dict[str, Any]] = {}
        for code in dict.fromkeys(str(r.get("test_code")) for r in abnormal):
            rng = await deps.tools.call("get_reference_range", test_code=code)
            ranges[code] = rng if isinstance(rng, dict) else {}
        sources = {f"result:{order_id}:{r.get('test_code')}": {k: r.get(k) for k in ("test_code", "value", "unit",
                                                                                     "flag")} for r in abnormal}
        sources.update({f"range:{c}": {k: v.get(k) for k in ("low", "high")} for c, v in ranges.items()})
        hits = []
        if deps.retriever is not None:
            q = "patient explanation " + " ".join(ranges)
            hits = await deps.retriever.search(self.name, q, ["lab_reference"], k=3, audience="staff")
        fallback = False
        try:
            exp = await deps.llm.structured(
                self.name, SYSTEM_EXPLAIN, "Explain these results for the patient.", LabExplanation,
                data={"results": list(sources.values())[: len(abnormal)], "reference_ranges": ranges,
                      "sources": sources, "guidance": [t for t, _ in hits]})
            assert isinstance(exp, LabExplanation)
            exp.source_refs = [s for s in exp.source_refs if s in sources]
            if _DIAGNOSTIC.search(exp.text) or not exp.text.strip():
                raise ValueError("diagnostic language in draft")
        except Exception as e:  # noqa: BLE001 — safe template (still needs doctor approval)
            log.warning("lab_results.template_fallback", extra={"error_code": getattr(e, "code", type(e).__name__)})
            exp, fallback = LabExplanation(text=template_explanation(abnormal, ranges),
                                           source_refs=list(sources)), True
        if not exp.source_refs:
            exp.source_refs = list(sources)
        saved = await deps.tools.call("save_explanation_draft", order_id=order_id, text=exp.text)
        exp_id = str(saved.get("id", "")) if isinstance(saved, dict) else str(saved or "")
        data = {**out_data, **exp.model_dump(), "explanation_id": exp_id, "explanation_drafted": True,
                "fallback_template": fallback}
        approval = ApprovalRequest(action_type="release_lab_explanation", required_role="doctor",
                                   resource_ref=exp_id, patient_id=str(patient_id) if patient_id else None,
                                   draft={"order_id": order_id, **exp.model_dump(), "sources": sources})
        prefix = "Critical alert sent to the ordering doctor. " if out_data.get("doctor_notified") else ""
        return AgentResponse(agent=self.name, status="pending_approval", data=data, approval=approval,
                             citations=[c for _, c in hits],
                             reply=prefix + "Patient explanation drafted; awaiting doctor approval before release.")
