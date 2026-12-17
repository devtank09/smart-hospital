"""Bed & Ward REST API v1 (docs/03 §9, BED-1)."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import occupancy
from app.db_models import Admission, Bed, Ward
from app.domain import bed_days, can_cancel
from sh_common.app import SessionDep
from sh_common.audit import audit
from sh_common.auth import Caller, require_role
from sh_common.db import utcnow
from sh_common.errors import Conflict, NotFound
from sh_common.outbox import publish_event
from sh_common.privacy import patient_ref

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["bed-ward"])

READ = require_role("nurse", "doctor", "receptionist", "admin", "system")
ADMIT = require_role("nurse", "doctor")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AdmissionIn(_In):
    patient_id: uuid.UUID
    bed_id: uuid.UUID
    admitting_doctor_id: uuid.UUID


class TransferIn(_In):
    to_bed_id: uuid.UUID


class CancelIn(_In):
    reason_code: str = Field(default="entered_in_error", min_length=2, max_length=40)


class BedStatusIn(_In):
    status: Literal["free", "cleaning", "maintenance"]


def ward_out(w: Ward) -> dict:
    return {"id": str(w.id), "code": w.code, "name": w.name, "type": w.type, "capacity": w.capacity}


def bed_out(b: Bed, ward_code: str | None = None) -> dict:
    return {"id": str(b.id), "ward_id": str(b.ward_id), "ward_code": ward_code, "label": b.label,
            "status": b.status,
            "current_admission_id": str(b.current_admission_id) if b.current_admission_id else None}


def admission_out(a: Admission) -> dict:
    return {"id": str(a.id), "patient_id": str(a.patient_id), "bed_id": str(a.bed_id),
            "admitting_doctor_id": str(a.admitting_doctor_id), "status": a.status,
            "admitted_at": a.admitted_at.isoformat(),
            "discharged_at": a.discharged_at.isoformat() if a.discharged_at else None,
            "reason_code": a.reason_code}


async def _lock_bed(s: AsyncSession, bed_id: uuid.UUID) -> tuple[Bed, Ward]:
    bed = (await s.execute(select(Bed).where(Bed.id == bed_id).with_for_update())).scalar_one_or_none()
    if bed is None:
        raise NotFound("Bed not found")
    return bed, await s.get(Ward, bed.ward_id)


async def _active_admission(s: AsyncSession, admission_id: uuid.UUID) -> Admission:
    a = (await s.execute(select(Admission).where(Admission.id == admission_id).with_for_update())
         ).scalar_one_or_none()
    if a is None:
        raise NotFound("Admission not found")
    if a.status != "active":
        raise Conflict(f"Admission is {a.status}")
    return a


async def _commit(s: AsyncSession, msg: str) -> None:
    try:
        await s.commit()
    except IntegrityError as e:
        await s.rollback()
        raise Conflict(msg) from e


@router.get("/wards")
async def list_wards(caller: Caller = Depends(READ), s: AsyncSession = Depends(SessionDep)):
    rows = (await s.execute(select(Ward).order_by(Ward.code))).scalars()
    return {"items": [ward_out(w) for w in rows]}


@router.get("/beds")
async def list_beds(ward: str | None = None, status: str | None = None, caller: Caller = Depends(READ),
                    s: AsyncSession = Depends(SessionDep)):
    q = select(Bed, Ward.code).join(Ward, Bed.ward_id == Ward.id)
    if ward:
        q = q.where(Ward.code == ward.upper())
    if status:
        q = q.where(Bed.status == status)
    rows = (await s.execute(q.order_by(Bed.label))).all()
    return {"items": [bed_out(b, code) for b, code in rows], "total": len(rows)}


@router.put("/beds/{bed_id}")
async def set_bed_status(bed_id: uuid.UUID, body: BedStatusIn, caller: Caller = Depends(require_role("nurse", "admin")),
                         s: AsyncSession = Depends(SessionDep)):
    bed, ward = await _lock_bed(s, bed_id)
    if bed.status == "occupied" or bed.current_admission_id is not None:
        raise Conflict("Bed is occupied; discharge or transfer the patient first")
    bed.status = body.status
    await s.commit()
    log.info("bed.status_changed", extra={"resource_type": "bed", "resource_id": str(bed.id), "status": bed.status})
    return bed_out(bed, ward.code)


@router.get("/occupancy")
async def get_occupancy(caller: Caller = Depends(require_role("nurse", "admin", "system")),
                        s: AsyncSession = Depends(SessionDep)):
    items = await occupancy.compute(s)
    cap = sum(i["capacity"] for i in items)
    occ = sum(i["occupied"] for i in items)
    return {"items": items, "total": {"capacity": cap, "occupied": occ,
                                      "ratio": round(occ / cap, 4) if cap else 0.0},
            "as_of": utcnow().isoformat()}


@router.get("/admissions")
async def list_admissions(status: str | None = None, patient_id: uuid.UUID | None = None,
                          caller: Caller = Depends(READ), s: AsyncSession = Depends(SessionDep)):
    q = select(Admission)
    if status:
        q = q.where(Admission.status == status)
    if patient_id:
        q = q.where(Admission.patient_id == patient_id)
    rows = (await s.execute(q.order_by(Admission.admitted_at.desc()).limit(500))).scalars().all()
    await audit(s, caller, "read", "admission", patient_id or "list", patient_id=patient_id, commit=True)
    return {"items": [admission_out(a) for a in rows]}


@router.post("/admissions", status_code=201)
async def admit(body: AdmissionIn, caller: Caller = Depends(ADMIT), s: AsyncSession = Depends(SessionDep)):
    bed, ward = await _lock_bed(s, body.bed_id)
    if bed.status != "free":
        raise Conflict(f"Bed is {bed.status}")
    now = utcnow()
    a = Admission(patient_id=body.patient_id, bed_id=bed.id, admitting_doctor_id=body.admitting_doctor_id,
                  status="active", admitted_at=now)
    s.add(a)
    try:
        await s.flush()
    except IntegrityError as e:
        await s.rollback()
        raise Conflict("Bed is occupied or the patient already has an active admission") from e
    bed.status, bed.current_admission_id = "occupied", a.id
    await publish_event(s, "PatientAdmitted", {
        "admission_id": str(a.id), "patient_id": str(a.patient_id), "bed_id": str(bed.id),
        "ward_code": ward.code, "ward_type": ward.type, "admitted_at": now}, patient_id=a.patient_id)
    await audit(s, caller, "create", "admission", a.id, patient_id=a.patient_id)
    await _commit(s, "Bed is occupied or the patient already has an active admission")
    log.info("bed.admitted", extra={"resource_type": "admission", "resource_id": str(a.id), "patient_ref": patient_ref(a.patient_id),
                                    "ward": ward.code})
    return admission_out(a) | {"ward_code": ward.code, "ward_type": ward.type}


@router.get("/admissions/{admission_id}")
async def get_admission(admission_id: uuid.UUID, caller: Caller = Depends(READ),
                        s: AsyncSession = Depends(SessionDep)):
    a = await s.get(Admission, admission_id)
    if a is None:
        raise NotFound("Admission not found")
    await audit(s, caller, "read", "admission", a.id, patient_id=a.patient_id, commit=True)
    return admission_out(a)


@router.post("/admissions/{admission_id}/transfer")
async def transfer(admission_id: uuid.UUID, body: TransferIn, caller: Caller = Depends(require_role("nurse")),
                   s: AsyncSession = Depends(SessionDep)):
    a = await _active_admission(s, admission_id)
    if a.bed_id == body.to_bed_id:
        raise Conflict("Patient is already in that bed")
    # lock beds in a stable order to avoid deadlocks
    first, second = sorted([a.bed_id, body.to_bed_id], key=str)
    locked = {first: await _lock_bed(s, first), second: await _lock_bed(s, second)}
    old_bed, _ = locked[a.bed_id]
    new_bed, new_ward = locked[body.to_bed_id]
    if new_bed.status != "free":
        raise Conflict(f"Target bed is {new_bed.status}")
    old_bed.status, old_bed.current_admission_id = "cleaning", None
    a.bed_id = new_bed.id
    new_bed.status, new_bed.current_admission_id = "occupied", a.id
    await publish_event(s, "PatientTransferred", {
        "admission_id": str(a.id), "patient_id": str(a.patient_id), "from_bed_id": str(old_bed.id),
        "to_bed_id": str(new_bed.id), "ward_type": new_ward.type}, patient_id=a.patient_id)
    await audit(s, caller, "update", "admission", a.id, patient_id=a.patient_id)
    await _commit(s, "Target bed is occupied")
    return admission_out(a) | {"ward_code": new_ward.code, "ward_type": new_ward.type}


@router.post("/admissions/{admission_id}/discharge")
async def discharge(admission_id: uuid.UUID, caller: Caller = Depends(ADMIT),
                    s: AsyncSession = Depends(SessionDep)):
    a = await _active_admission(s, admission_id)
    bed, ward = await _lock_bed(s, a.bed_id)
    now = utcnow()
    a.status, a.discharged_at = "discharged", now
    bed.status, bed.current_admission_id = "cleaning", None
    days = bed_days(a.admitted_at, now)
    await publish_event(s, "PatientDischarged", {
        "admission_id": str(a.id), "patient_id": str(a.patient_id), "bed_id": str(bed.id),
        "discharged_at": now, "bed_days": days, "ward_type": ward.type}, patient_id=a.patient_id)
    await audit(s, caller, "update", "admission", a.id, patient_id=a.patient_id)
    await s.commit()
    return admission_out(a) | {"bed_days": days, "ward_type": ward.type}


@router.post("/admissions/{admission_id}/cancel")
async def cancel(admission_id: uuid.UUID, body: CancelIn | None = None,
                 caller: Caller = Depends(require_role("nurse", "admin")), s: AsyncSession = Depends(SessionDep)):
    a = await _active_admission(s, admission_id)
    if not can_cancel(a.admitted_at, utcnow()):
        raise Conflict("Admissions can only be cancelled within 2 hours; discharge instead")
    bed, _ = await _lock_bed(s, a.bed_id)
    reason = body.reason_code if body else "entered_in_error"
    a.status, a.reason_code = "cancelled", reason
    bed.status, bed.current_admission_id = "free", None
    await publish_event(s, "AdmissionCancelled", {
        "admission_id": str(a.id), "patient_id": str(a.patient_id), "reason_code": reason},
        patient_id=a.patient_id)
    await audit(s, caller, "update", "admission", a.id, patient_id=a.patient_id)
    await s.commit()
    return admission_out(a)
