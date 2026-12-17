"""Lab REST API v1 (docs/03 §6). Lab values are PHI: never logged and never put on spans."""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import CriticalAlert, Explanation, LabOrder, LabResult, ReferenceRange, TestCatalog
from app.domain import CRITICAL_FLAGS, Range, can_transition, flag_value, is_abnormal
from sh_common.app import SessionDep
from sh_common.audit import audit
from sh_common.auth import STAFF_ROLES, Caller, require_role
from sh_common.db import utcnow
from sh_common.errors import Conflict, NotFound, ValidationFailed
from sh_common.outbox import publish_event
from sh_common.telemetry import M

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/lab", tags=["lab"])

RESULT_READERS = require_role("doctor", "nurse", "lab_technician", "system", "patient")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StatusIn(_In):
    status: Literal["sample_collected", "in_progress"]


class ResultIn(_In):
    test_code: str = Field(min_length=1, max_length=20)
    value: float


class ResultsIn(_In):
    results: list[ResultIn] = Field(min_length=1, max_length=50)


class ExplanationIn(_In):
    text: str = Field(min_length=1, max_length=5000)


class RejectIn(_In):
    reason: str = Field(default="rejected", min_length=1, max_length=200)


# ---------------------------------------------------------------- helpers
def actor(c: Caller) -> str:
    return c.staff_id or c.sub


def _iso(v):
    return v.isoformat() if v else None


def _f(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


def order_out(o: LabOrder) -> dict:
    return {"id": str(o.id), "patient_id": str(o.patient_id), "encounter_id": str(o.encounter_id),
            "ordering_doctor_id": o.ordering_doctor_id, "tests": list(o.tests), "status": o.status,
            "ordered_at": _iso(o.ordered_at), "resulted_at": _iso(o.resulted_at)}


def result_out(r: LabResult) -> dict:
    return {"id": str(r.id), "test_code": r.test_code, "value": _f(r.value), "unit": r.unit, "flag": r.flag,
            "entered_by": r.entered_by, "entered_at": _iso(r.entered_at)}


def explanation_out(e: Explanation) -> dict:
    return {"id": str(e.id), "order_id": str(e.order_id), "patient_id": str(e.patient_id), "text": e.text,
            "status": e.status, "ai_generated": e.ai_generated, "released_by": e.released_by,
            "released_at": _iso(e.released_at), "reject_reason": e.reject_reason, "created_at": _iso(e.created_at)}


def alert_out(a: CriticalAlert, r: LabResult | None, o: LabOrder | None) -> dict:
    return {"id": str(a.id), "order_id": str(a.order_id), "result_id": str(a.result_id), "doctor_id": a.doctor_id,
            "patient_id": str(o.patient_id) if o else None, "test_code": r.test_code if r else None,
            "flag": r.flag if r else None, "value": _f(r.value) if r else None, "unit": r.unit if r else None,
            "status": a.status, "detected_at": _iso(a.detected_at), "sent_at": _iso(a.sent_at),
            "acknowledged_at": _iso(a.acknowledged_at), "ack_by": a.ack_by}


async def _order(s: AsyncSession, order_id: uuid.UUID, lock: bool = False) -> LabOrder:
    q = select(LabOrder).where(LabOrder.id == order_id)
    if lock:
        q = q.with_for_update()
    o = (await s.execute(q)).scalar_one_or_none()
    if o is None:
        raise NotFound("Lab order not found")
    return o


async def _views(s: AsyncSession, orders: list[LabOrder], released_only: bool) -> list[dict]:
    """Result views per order: {order..., results[], explanation (released), explanations[] (staff)}."""
    if not orders:
        return []
    ids = [o.id for o in orders]
    results: dict[uuid.UUID, list[LabResult]] = {i: [] for i in ids}
    for r in (await s.execute(select(LabResult).where(LabResult.order_id.in_(ids))
                              .order_by(LabResult.entered_at, LabResult.test_code))).scalars():
        results[r.order_id].append(r)
    expl: dict[uuid.UUID, list[Explanation]] = {i: [] for i in ids}
    for e in (await s.execute(select(Explanation).where(Explanation.order_id.in_(ids))
                              .order_by(Explanation.created_at))).scalars():
        expl[e.order_id].append(e)
    out = []
    for o in orders:
        released = [e for e in expl[o.id] if e.status == "released"]
        if released_only and not released:
            continue
        rs = results[o.id]
        view = {**order_out(o), "order_id": str(o.id), "abnormal": is_abnormal([r.flag for r in rs]),
                "results": [result_out(r) for r in rs],
                "explanation": explanation_out(released[-1]) if released else None}
        if not released_only:
            view["explanations"] = [explanation_out(e) for e in expl[o.id]]
        out.append(view)
    return out


async def _range(s: AsyncSession, code: str) -> ReferenceRange | None:
    return (await s.execute(select(ReferenceRange).where(ReferenceRange.test_code == code)
                            .order_by(ReferenceRange.sex.nulls_last()).limit(1))).scalar_one_or_none()


# ---------------------------------------------------------------- work queue
@router.get("/orders")
async def list_orders(status: str | None = None, caller: Caller = Depends(require_role("lab_technician", "doctor")),
                      s: AsyncSession = Depends(SessionDep)):
    q = select(LabOrder).order_by(LabOrder.ordered_at).limit(200)
    if status:
        q = q.where(LabOrder.status == status)
    items = [order_out(o) for o in (await s.execute(q)).scalars()]
    await audit(s, caller, "read", "lab_order_queue", status or "all")
    await s.commit()
    return {"items": items}


@router.put("/orders/{order_id}/status")
async def set_status(order_id: uuid.UUID, body: StatusIn, caller: Caller = Depends(require_role("lab_technician")),
                     s: AsyncSession = Depends(SessionDep)):
    o = await _order(s, order_id, lock=True)
    if not can_transition(o.status, body.status):
        raise Conflict(f"Cannot move order from {o.status} to {body.status}")
    o.status = body.status
    await audit(s, caller, "update", "lab_order", o.id, patient_id=o.patient_id)
    await s.commit()
    return order_out(o)


@router.post("/orders/{order_id}/results", status_code=201)
async def enter_results(order_id: uuid.UUID, body: ResultsIn, caller: Caller = Depends(require_role("lab_technician")),
                        s: AsyncSession = Depends(SessionDep)):
    o = await _order(s, order_id, lock=True)
    if o.status == "resulted":
        raise Conflict("Results already entered for this order")
    codes = [r.test_code.strip().upper() for r in body.results]
    if len(set(codes)) != len(codes):
        raise ValidationFailed("Duplicate test_code in results")
    unknown = [c for c in codes if c not in o.tests]
    if unknown:
        raise ValidationFailed("Test not part of this order",
                               details=[{"field": "results.test_code", "issue": c} for c in unknown])
    catalog = {c.code: c for c in (await s.execute(select(TestCatalog).where(TestCatalog.code.in_(codes)))).scalars()}
    now = utcnow()
    rows: list[tuple[LabResult, TestCatalog]] = []
    for code, r_in in zip(codes, body.results, strict=True):
        cat = catalog.get(code)
        if cat is None:
            raise ValidationFailed("Unknown test code", details=[{"field": "results.test_code", "issue": code}])
        rr = await _range(s, code)
        rng = Range(_f(rr.low), _f(rr.high), _f(rr.critical_low), _f(rr.critical_high)) if rr else Range(None, None)
        res = LabResult(id=uuid.uuid4(), order_id=o.id, test_code=code, value=Decimal(str(r_in.value)),
                        unit=cat.unit, flag=flag_value(r_in.value, rng), entered_by=actor(caller), entered_at=now)
        s.add(res)
        rows.append((res, cat))
    await s.flush()
    o.status, o.resulted_at = "resulted", now
    abnormal = is_abnormal([r.flag for r, _ in rows])
    await publish_event(s, "LabResultReady", {
        "order_id": str(o.id), "patient_id": str(o.patient_id), "ordering_doctor_id": o.ordering_doctor_id,
        "result_ref": f"lab:results/{o.id}", "abnormal": abnormal, "test_codes": codes}, patient_id=o.patient_id)
    alerts: list[CriticalAlert] = []
    for res, _cat in rows:
        if res.flag not in CRITICAL_FLAGS:
            continue
        a = CriticalAlert(id=uuid.uuid4(), order_id=o.id, result_id=res.id, doctor_id=o.ordering_doctor_id,
                          status="sent", detected_at=now, sent_at=now)
        s.add(a)
        alerts.append(a)
        # same transaction as the result rows (outbox) — T4
        await publish_event(s, "CriticalLabValueDetected", {
            "alert_id": str(a.id), "order_id": str(o.id), "patient_id": str(o.patient_id),
            "ordering_doctor_id": o.ordering_doctor_id, "test_code": res.test_code, "flag": res.flag,
            "value": float(res.value)}, patient_id=o.patient_id)
    await audit(s, caller, "create", "lab_result", o.id, patient_id=o.patient_id)
    await s.commit()

    tat_ms = max((now - o.ordered_at).total_seconds() * 1000, 0)
    for group in {cat.test_group for _, cat in rows}:
        M.lab_turnaround_ms.record(tat_ms, {"test_group": group})
    for a in alerts:
        M.lab_critical_alerts.add(1, {"status": "sent"})
        log.warning("lab.critical_alert.sent", extra={"resource_type": "critical_alert", "resource_id": str(a.id),
                                                      "status": "sent"})
    log.info("lab.result.entered", extra={"resource_type": "lab_order", "resource_id": str(o.id),
                                          "count": len(rows), "result": "abnormal" if abnormal else "normal"})
    return {**order_out(o), "order_id": str(o.id), "abnormal": abnormal,
            "results": [result_out(r) for r, _ in rows], "critical_alert_ids": [str(a.id) for a in alerts]}


# ---------------------------------------------------------------- results (reads)
@router.get("/results/{order_id}")
async def get_result(order_id: uuid.UUID, caller: Caller = Depends(RESULT_READERS),
                     s: AsyncSession = Depends(SessionDep)):
    o = await _order(s, order_id)
    caller.assert_patient_scope(o.patient_id)
    views = await _views(s, [o], released_only=caller.role == "patient")
    if not views:  # patient: not visible until an explanation is released
        raise NotFound("Result not available yet")
    await audit(s, caller, "read", "lab_result", o.id, patient_id=o.patient_id)
    await s.commit()
    return views[0]


@router.get("/results")
async def list_results(patient_id: uuid.UUID | None = None, encounter_id: uuid.UUID | None = None,
                       caller: Caller = Depends(RESULT_READERS), s: AsyncSession = Depends(SessionDep)):
    if caller.role == "patient":
        if patient_id is None:
            patient_id = uuid.UUID(str(caller.patient_id)) if caller.patient_id else None
        caller.assert_patient_scope(patient_id)
    if patient_id is None and encounter_id is None:
        raise ValidationFailed("patient_id or encounter_id is required")
    q = select(LabOrder).order_by(LabOrder.ordered_at.desc()).limit(100)
    if patient_id is not None:
        q = q.where(LabOrder.patient_id == patient_id)
    if encounter_id is not None:
        q = q.where(LabOrder.encounter_id == encounter_id)
    orders = list((await s.execute(q)).scalars())
    items = await _views(s, orders, released_only=caller.role == "patient")
    await audit(s, caller, "read", "lab_result_list", encounter_id or patient_id,
                patient_id=patient_id or (orders[0].patient_id if orders else None))
    await s.commit()
    return {"items": items}


@router.get("/reference-ranges/{test_code}")
async def reference_range(test_code: str, caller: Caller = Depends(require_role(*STAFF_ROLES, "system")),
                          s: AsyncSession = Depends(SessionDep)):
    code = test_code.upper()
    cat = await s.get(TestCatalog, code)
    if cat is None:
        raise NotFound("Unknown test code")
    ranges = (await s.execute(select(ReferenceRange).where(ReferenceRange.test_code == code))).scalars().all()
    rs = [{"sex": r.sex, "age_min": r.age_min, "age_max": r.age_max, "low": _f(r.low), "high": _f(r.high),
           "critical_low": _f(r.critical_low), "critical_high": _f(r.critical_high)} for r in ranges]
    first = rs[0] if rs else {}
    return {"test_code": cat.code, "name": cat.name, "test_group": cat.test_group, "unit": cat.unit,
            "price": str(cat.price), "low": first.get("low"), "high": first.get("high"),
            "critical_low": first.get("critical_low"), "critical_high": first.get("critical_high"), "ranges": rs}


# ---------------------------------------------------------------- critical alerts (ADR-014)
@router.get("/critical-alerts")
async def list_alerts(status: str | None = None, caller: Caller = Depends(require_role("doctor", "admin")),
                      s: AsyncSession = Depends(SessionDep)):
    q = (select(CriticalAlert, LabResult, LabOrder).join(LabResult, CriticalAlert.result_id == LabResult.id)
         .join(LabOrder, CriticalAlert.order_id == LabOrder.id).order_by(CriticalAlert.detected_at.desc()).limit(200))
    if status:
        q = q.where(CriticalAlert.status == status)
    items = [alert_out(a, r, o) for a, r, o in (await s.execute(q)).all()]
    await audit(s, caller, "read", "critical_alert_list", status or "all")
    await s.commit()
    return {"items": items}


@router.post("/critical-alerts/{alert_id}/acknowledge")
async def acknowledge(alert_id: uuid.UUID, caller: Caller = Depends(require_role("doctor")),
                      s: AsyncSession = Depends(SessionDep)):
    a = (await s.execute(select(CriticalAlert).where(CriticalAlert.id == alert_id).with_for_update())
         ).scalar_one_or_none()
    if a is None:
        raise NotFound("Critical alert not found")
    if a.status == "acknowledged":
        raise Conflict("Alert already acknowledged")
    a.status, a.acknowledged_at, a.ack_by = "acknowledged", utcnow(), actor(caller)
    o = await s.get(LabOrder, a.order_id)
    r = await s.get(LabResult, a.result_id)
    await audit(s, caller, "update", "critical_alert", a.id, patient_id=o.patient_id if o else None)
    await s.commit()
    M.lab_critical_alerts.add(1, {"status": "acknowledged"})
    ack_ms = int(((a.acknowledged_at - (a.sent_at or a.detected_at)).total_seconds()) * 1000)
    log.info("lab.critical_alert.acknowledged", extra={"resource_type": "critical_alert", "resource_id": str(a.id),
                                                       "status": "acknowledged", "duration_ms": ack_ms})
    return alert_out(a, r, o)


# ---------------------------------------------------------------- patient explanations (AI draft → doctor release)
@router.post("/orders/{order_id}/explanations", status_code=201)
async def save_explanation_draft(order_id: uuid.UUID, body: ExplanationIn,
                                 caller: Caller = Depends(require_role("system")),
                                 s: AsyncSession = Depends(SessionDep)):
    o = await _order(s, order_id)
    if o.status != "resulted":
        raise Conflict("Order has no results yet")
    e = Explanation(order_id=o.id, patient_id=o.patient_id, text=body.text, status="draft", ai_generated=True)
    s.add(e)
    await s.flush()
    await audit(s, caller, "create", "lab_explanation", e.id, patient_id=o.patient_id)
    await s.commit()
    return explanation_out(e)


async def _draft(s: AsyncSession, explanation_id: uuid.UUID) -> Explanation:
    e = (await s.execute(select(Explanation).where(Explanation.id == explanation_id).with_for_update())
         ).scalar_one_or_none()
    if e is None:
        raise NotFound("Explanation not found")
    if e.status != "draft":
        raise Conflict(f"Explanation is already {e.status}")
    return e


@router.post("/explanations/{explanation_id}/release")
async def release_explanation(explanation_id: uuid.UUID, caller: Caller = Depends(require_role("doctor")),
                              s: AsyncSession = Depends(SessionDep)):
    e = await _draft(s, explanation_id)
    e.status, e.released_by, e.released_at = "released", actor(caller), utcnow()
    await audit(s, caller, "approve", "lab_explanation", e.id, patient_id=e.patient_id)
    await s.commit()
    return explanation_out(e)


@router.post("/explanations/{explanation_id}/reject")
async def reject_explanation(explanation_id: uuid.UUID, body: RejectIn | None = None,
                             caller: Caller = Depends(require_role("doctor")),
                             s: AsyncSession = Depends(SessionDep)):
    e = await _draft(s, explanation_id)
    e.status, e.reject_reason = "rejected", (body.reason if body else "rejected")
    await audit(s, caller, "update", "lab_explanation", e.id, patient_id=e.patient_id)
    await s.commit()
    return explanation_out(e)
