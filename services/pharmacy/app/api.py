"""Pharmacy & Inventory REST API v1 (docs/03 §7). Roles per docs/06 §2."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Dispense, Drug, PharmacistDecision, QueueItem, SafetyCheck, Stock
from app.domain import check_allergy, check_dose, check_stock, crossed_reorder, dispense_quantity, is_grounded
from sh_common.app import SessionDep
from sh_common.audit import audit
from sh_common.auth import Caller, require_role
from sh_common.errors import Conflict, NotFound, StockInsufficient, ValidationFailed
from sh_common.outbox import publish_event
from sh_common.telemetry import M

router = APIRouter(prefix="/v1", tags=["pharmacy"])

PHARMACIST = require_role("pharmacist")
QUEUE_READ = require_role("pharmacist", "system")
SAFETY_WRITE = require_role("pharmacist", "system")
STOCK_READ = require_role("pharmacist", "admin", "nurse", "system")
DRUG_READ = require_role("doctor", "pharmacist", "nurse", "admin", "system")

QUEUE_STATUSES = ("pending_check", "awaiting_pharmacist", "approved", "overridden", "rejected", "dispensed")
DECISION_STATUS = {"approve": "approved", "override": "overridden", "reject": "rejected"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    doc_id: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=300)
    chunk: str | None = Field(default=None, max_length=4000)


class WarningIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: Literal["interaction", "allergy", "dose", "stock"]
    severity: Literal["low", "medium", "high"]
    message: str = Field(min_length=1, max_length=1000)
    source: SourceIn | None = None
    drug_id: str | None = None


class AllergyIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    substance: str | None = Field(default=None, max_length=120)
    substance_class: str | None = Field(default=None, max_length=60)


class SafetyCheckIn(_In):
    warnings: list[WarningIn] = Field(default_factory=list, max_length=100)
    allergies: list[AllergyIn] | None = None
    ai_generated: bool = True


class DecisionIn(_In):
    decision: Literal["approve", "override", "reject"]
    reason: str | None = Field(default=None, max_length=2000)


class DispenseIn(_In):
    prescription_id: uuid.UUID


# ---------------------------------------------------------------- helpers
def drug_out(d: Drug, stock: Stock | None = None) -> dict:
    out = {"id": str(d.id), "code": d.code, "name": d.name, "generic_name": d.generic_name,
           "category": d.category, "drug_class": d.drug_class, "form": d.form, "strength": d.strength,
           "max_daily_dose": float(d.max_daily_dose) if d.max_daily_dose is not None else None, "unit": d.unit,
           "price": str(d.price), "reorder_level": d.reorder_level}
    if stock is not None:
        out["stock_quantity"] = stock.quantity
        out["below_reorder"] = stock.quantity <= d.reorder_level
    return out


def stock_out(d: Drug, st: Stock) -> dict:
    return {"drug_id": str(d.id), "code": d.code, "name": d.name, "category": d.category,
            "quantity": st.quantity, "reorder_level": d.reorder_level,
            "below_reorder": st.quantity <= d.reorder_level, "version": st.version}


async def resolve_drug(s: AsyncSession, ref: str) -> Drug | None:
    """A prescription drug_id may be the catalogue UUID or the drug code."""
    try:
        return await s.get(Drug, uuid.UUID(str(ref)))
    except ValueError:
        return (await s.execute(select(Drug).where(Drug.code == str(ref).upper()))).scalar_one_or_none()


async def _queue_item(s: AsyncSession, prescription_id: uuid.UUID, lock: bool = False) -> QueueItem:
    q = select(QueueItem).where(QueueItem.prescription_id == prescription_id)
    if lock:
        q = q.with_for_update()
    item = (await s.execute(q)).scalar_one_or_none()
    if item is None:
        raise NotFound("Prescription not in the pharmacy queue")
    return item


async def _latest_check(s: AsyncSession, pid: uuid.UUID) -> SafetyCheck | None:
    return (await s.execute(select(SafetyCheck).where(SafetyCheck.prescription_id == pid)
                            .order_by(SafetyCheck.created_at.desc()).limit(1))).scalar_one_or_none()


async def _latest_decision(s: AsyncSession, pid: uuid.UUID) -> PharmacistDecision | None:
    return (await s.execute(select(PharmacistDecision).where(PharmacistDecision.prescription_id == pid)
                            .order_by(PharmacistDecision.decided_at.desc()).limit(1))).scalar_one_or_none()


def decision_out(d: PharmacistDecision | None) -> dict | None:
    if d is None:
        return None
    return {"id": str(d.id), "decision": d.decision, "reason": d.reason, "pharmacist_id": d.pharmacist_id,
            "decided_at": d.decided_at.isoformat()}


async def _enriched_items(s: AsyncSession, item: QueueItem) -> list[dict]:
    out = []
    for it in item.items:
        drug = await resolve_drug(s, it["drug_id"])
        row = dict(it)
        if drug is not None:
            stock = await s.get(Stock, drug.id)
            row.update({"drug_name": drug.name, "drug_code": drug.code, "drug_class": drug.drug_class,
                        "drug_unit": drug.unit, "strength": drug.strength,
                        "max_daily_dose": float(drug.max_daily_dose) if drug.max_daily_dose is not None else None,
                        "qty": dispense_quantity(it["dose"], it.get("unit", ""), it.get("frequency", ""),
                                                 it.get("days", 1), drug.strength, drug.unit),
                        "available": stock.quantity if stock else 0})
        out.append(row)
    return out


def queue_out(item: QueueItem) -> dict:
    return {"prescription_id": str(item.prescription_id), "patient_id": str(item.patient_id),
            "encounter_id": str(item.encounter_id) if item.encounter_id else None,
            "prescriber_id": item.prescriber_id, "status": item.status, "items": item.items,
            "received_at": item.received_at.isoformat()}


# ---------------------------------------------------------------- queue
@router.get("/pharmacy/queue")
async def list_queue(status: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                     caller: Caller = Depends(QUEUE_READ), s: AsyncSession = Depends(SessionDep)):
    if status and status not in QUEUE_STATUSES:
        raise ValidationFailed(f"status must be one of {', '.join(QUEUE_STATUSES)}")
    q = select(QueueItem)
    cq = select(func.count()).select_from(QueueItem)
    if status:
        q, cq = q.where(QueueItem.status == status), cq.where(QueueItem.status == status)
    total = (await s.execute(cq)).scalar_one()
    rows = (await s.execute(q.order_by(QueueItem.received_at).offset((page - 1) * page_size).limit(page_size))
            ).scalars().all()
    await audit(s, caller, "read", "prescription_queue", status or "all", commit=True)
    return {"items": [queue_out(r) for r in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/pharmacy/queue/{prescription_id}")
async def get_queue_item(prescription_id: uuid.UUID, caller: Caller = Depends(QUEUE_READ),
                         s: AsyncSession = Depends(SessionDep)):
    item = await _queue_item(s, prescription_id)
    check = await _latest_check(s, prescription_id)
    dispense = (await s.execute(select(Dispense).where(Dispense.prescription_id == prescription_id))
                ).scalar_one_or_none()
    out = queue_out(item)
    out["items"] = await _enriched_items(s, item)
    out["warnings"] = check.warnings if check else []
    out["safety_check"] = ({"id": str(check.id), "ai_generated": check.ai_generated,
                            "created_at": check.created_at.isoformat()} if check else None)
    out["decision"] = decision_out(await _latest_decision(s, prescription_id))
    out["dispense"] = ({"id": str(dispense.id), "items": dispense.items,
                        "dispensed_at": dispense.dispensed_at.isoformat()} if dispense else None)
    await audit(s, caller, "read", "prescription", prescription_id, patient_id=item.patient_id, commit=True)
    return out


@router.post("/pharmacy/queue/{prescription_id}/safety-checks", status_code=201)
async def save_safety_check(prescription_id: uuid.UUID, body: SafetyCheckIn, caller: Caller = Depends(SAFETY_WRITE),
                            s: AsyncSession = Depends(SessionDep)):
    """Store warnings (AG-5, L1 advisory). Deterministic allergy/dose/stock rules are merged with the agent's
    warnings; agent warnings without a cited source are dropped (grounding rule)."""
    item = await _queue_item(s, prescription_id, lock=True)
    if item.status not in ("pending_check", "awaiting_pharmacist"):
        raise Conflict(f"Safety checks cannot be added in status '{item.status}'")
    enriched = await _enriched_items(s, item)
    known = [e for e in enriched if "drug_class" in e]
    rule_warnings: list[dict] = []
    if body.allergies:
        rule_warnings += check_allergy(known, [a.model_dump() for a in body.allergies])
    rule_warnings += check_dose(known)
    rule_warnings += check_stock(known)
    agent_warnings = [w.model_dump(exclude_none=True) for w in body.warnings]
    grounded = [w for w in agent_warnings if is_grounded(w)]
    warnings = rule_warnings + grounded
    check = SafetyCheck(prescription_id=prescription_id, warnings=warnings, ai_generated=body.ai_generated,
                        created_by=caller.actor_id)
    s.add(check)
    item.status = "awaiting_pharmacist"
    await audit(s, caller, "create", "safety_check", prescription_id, patient_id=item.patient_id)
    await s.commit()
    return {"id": str(check.id), "prescription_id": str(prescription_id), "status": item.status,
            "warnings": warnings, "dropped_ungrounded": len(agent_warnings) - len(grounded)}


@router.post("/pharmacy/queue/{prescription_id}/decision", status_code=201)
async def decide(prescription_id: uuid.UUID, body: DecisionIn, caller: Caller = Depends(PHARMACIST),
                 s: AsyncSession = Depends(SessionDep)):
    reason = (body.reason or "").strip()
    if body.decision in ("override", "reject") and not reason:
        raise ValidationFailed("A reason is required to override or reject",
                               details=[{"field": "reason", "issue": "required"}])
    item = await _queue_item(s, prescription_id, lock=True)
    if item.status in ("rejected", "dispensed"):
        raise Conflict(f"Prescription already {item.status}")
    d = PharmacistDecision(prescription_id=prescription_id, decision=body.decision, reason=reason or None,
                           pharmacist_id=caller.staff_id or caller.actor_id)
    s.add(d)
    item.status = DECISION_STATUS[body.decision]
    await audit(s, caller, "approve", "prescription", prescription_id, patient_id=item.patient_id)
    await s.commit()
    return {"prescription_id": str(prescription_id), "status": item.status, "decision": decision_out(d)}


# ---------------------------------------------------------------- dispense
async def _decrement(s: AsyncSession, drug: Drug, qty: int) -> tuple[int, int]:
    """Atomic optimistic decrement (version check). Returns (before, after)."""
    for _ in range(5):
        st = await s.get(Stock, drug.id, populate_existing=True)
        if st is None or st.quantity < qty:
            raise StockInsufficient(f"Insufficient stock for {drug.code}",
                                    details=[{"field": "drug_id", "issue": str(drug.id)}])
        before = st.quantity
        res = await s.execute(update(Stock).where(Stock.drug_id == drug.id, Stock.version == st.version,
                                                  Stock.quantity >= qty)
                              .values(quantity=Stock.quantity - qty, version=Stock.version + 1)
                              .returning(Stock.quantity).execution_options(synchronize_session=False))
        after = res.scalar_one_or_none()
        if after is not None:
            return before, after
    raise Conflict("Stock changed concurrently; retry")


@router.post("/dispense", status_code=201)
async def dispense(body: DispenseIn, caller: Caller = Depends(PHARMACIST), s: AsyncSession = Depends(SessionDep)):
    item = await _queue_item(s, body.prescription_id, lock=True)
    if item.status == "dispensed":
        raise Conflict("Prescription already dispensed")
    decision = await _latest_decision(s, body.prescription_id)
    if decision is None or decision.decision not in ("approve", "override") or item.status not in (
            "approved", "overridden"):
        raise Conflict("Dispensing requires an approve or override decision by a pharmacist")
    lines: list[dict] = []
    low: list[tuple[Drug, int]] = []
    for it in item.items:
        drug = await resolve_drug(s, it["drug_id"])
        if drug is None:
            raise ValidationFailed("Unknown drug in prescription", details=[{"field": "drug_id",
                                                                              "issue": "unknown"}])
        qty = dispense_quantity(it["dose"], it.get("unit", ""), it.get("frequency", ""), it.get("days", 1),
                                drug.strength, drug.unit)
        before, after = await _decrement(s, drug, qty)
        if crossed_reorder(before, after, drug.reorder_level):
            low.append((drug, after))
        lines.append({"drug_id": str(drug.id), "qty": qty})
    disp = Dispense(prescription_id=item.prescription_id, items=lines, dispensed_by=caller.staff_id or caller.actor_id)
    s.add(disp)
    await s.flush()
    item.status = "dispensed"
    await publish_event(s, "MedicationDispensed", {"dispense_id": str(disp.id),
                                                   "prescription_id": str(item.prescription_id),
                                                   "patient_id": str(item.patient_id), "items": lines},
                        patient_id=item.patient_id)
    for drug, level in low:
        await publish_event(s, "StockBelowReorderLevel", {"drug_id": str(drug.id), "category": drug.category,
                                                          "level": level, "reorder_level": drug.reorder_level})
    await audit(s, caller, "create", "dispense", disp.id, patient_id=item.patient_id)
    await s.commit()
    for drug, _ in low:
        M.pharmacy_stock_low.add(1, {"category": drug.category})
    return {"id": str(disp.id), "prescription_id": str(item.prescription_id), "items": lines,
            "status": item.status, "stock_alerts": [str(d.id) for d, _ in low]}


# ---------------------------------------------------------------- stock & drugs
@router.get("/stock")
async def list_stock(below_reorder: bool | None = None, drug_id: str | None = None, category: str | None = None,
                     caller: Caller = Depends(STOCK_READ), s: AsyncSession = Depends(SessionDep)):
    q = select(Drug, Stock).join(Stock, Stock.drug_id == Drug.id)
    if drug_id:
        drug = await resolve_drug(s, drug_id)
        if drug is None:
            raise NotFound("Drug not found")
        q = q.where(Drug.id == drug.id)
    if category:
        q = q.where(Drug.category == category)
    if below_reorder is True:
        q = q.where(Stock.quantity <= Drug.reorder_level)
    elif below_reorder is False:
        q = q.where(Stock.quantity > Drug.reorder_level)
    rows = (await s.execute(q.order_by(Drug.code))).all()
    return {"items": [stock_out(d, st) for d, st in rows]}


@router.get("/drugs")
async def list_drugs(query: str | None = Query(None, max_length=80), drug_class: str | None = None,
                     page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                     caller: Caller = Depends(DRUG_READ), s: AsyncSession = Depends(SessionDep)):
    q = select(Drug)
    if query:
        like = f"%{query.lower()}%"
        q = q.where(or_(func.lower(Drug.name).like(like), func.lower(Drug.generic_name).like(like),
                        func.lower(Drug.code).like(like)))
    if drug_class:
        q = q.where(Drug.drug_class == drug_class)
    rows = (await s.execute(q.order_by(Drug.name))).scalars().all()
    start = (page - 1) * page_size
    return {"items": [drug_out(d) for d in rows[start:start + page_size]], "page": page, "page_size": page_size,
            "total": len(rows)}


@router.get("/drugs/{drug_id}")
async def get_drug(drug_id: str, caller: Caller = Depends(DRUG_READ), s: AsyncSession = Depends(SessionDep)):
    d = await resolve_drug(s, drug_id)
    if d is None:
        raise NotFound("Drug not found")
    return drug_out(d, await s.get(Stock, d.id))
