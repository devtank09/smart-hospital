"""Appointment REST API v1 (docs/03 §4, ADR-019)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import ACTIVE_STATUSES, Appointment, IdempotencyKey, WaitingList
from app.domain import OFFER_TTL, SlotCatalog, SlotDef, free_slots, no_show_rate, to_utc, wait_stats
from sh_common.app import CtxDep, ServiceContext, SessionDep
from sh_common.audit import audit
from sh_common.auth import Caller, require_role
from sh_common.db import utcnow
from sh_common.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sh_common.outbox import publish_event
from sh_common.telemetry import M

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["appointment"])
IDEMPOTENCY_TTL = timedelta(hours=24)
Channel = Literal["agent", "portal", "reception"]
DEFAULT_CHANNEL = {"patient": "portal", "receptionist": "reception", "system": "agent"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BookIn(_In):
    patient_id: uuid.UUID
    doctor_id: uuid.UUID
    slot_start: datetime
    channel: Channel | None = None


class RescheduleIn(_In):
    slot_start: datetime
    doctor_id: uuid.UUID | None = None
    version: int = Field(ge=1)


class CancelIn(_In):
    reason: str | None = Field(default=None, max_length=120)


class WalkInIn(_In):
    patient_id: uuid.UUID
    department_code: str = Field(min_length=2, max_length=10)
    doctor_id: uuid.UUID | None = None


class WaitlistIn(_In):
    patient_id: uuid.UUID
    department_code: str = Field(min_length=2, max_length=10)
    doctor_id: uuid.UUID | None = None
    preferred_date: date | None = None


# ---------------------------------------------------------------- helpers
def appt_out(a: Appointment) -> dict:
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"id": str(a.id), "code": a.code, "patient_id": str(a.patient_id),
            "doctor_id": str(a.doctor_id) if a.doctor_id else None, "department_code": a.department_code,
            "slot_start": iso(a.slot_start), "type": a.type, "status": a.status, "channel": a.channel,
            "checked_in_at": iso(a.checked_in_at), "consultation_started_at": iso(a.consultation_started_at),
            "cancel_reason": a.cancel_reason, "version": a.version}


def wl_out(w: WaitingList) -> dict:
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"id": str(w.id), "patient_id": str(w.patient_id), "department_code": w.department_code,
            "doctor_id": str(w.doctor_id) if w.doctor_id else None,
            "preferred_date": iso(w.preferred_date), "status": w.status,
            "offered_slot_start": iso(w.offered_slot_start),
            "offered_doctor_id": str(w.offered_doctor_id) if w.offered_doctor_id else None,
            "offer_expires_at": iso(w.offer_expires_at),
            "appointment_id": str(w.appointment_id) if w.appointment_id else None}


def _scope(caller: Caller, patient_id) -> None:
    """Patients act only for themselves; a system (agent) token carrying a patient_id is bound to it too."""
    caller.assert_patient_scope(patient_id)
    if caller.role == "system" and caller.patient_id and str(caller.patient_id) != str(patient_id):
        raise Forbidden("Agent token is bound to a different patient")


def _catalog(ctx: ServiceContext) -> SlotCatalog:
    return ctx.extra.setdefault("slot_catalog", SlotCatalog())


async def _slot_or_reject(ctx: ServiceContext, doctor_id: uuid.UUID, slot_start: datetime) -> SlotDef:
    sd = await _catalog(ctx).find(ctx.extra["doctor_staff"], str(doctor_id), to_utc(slot_start))
    if sd is None:
        raise ValidationFailed("Slot does not exist or is blocked",
                               details=[{"field": "slot_start", "issue": "slot not available"}])
    return sd


async def _get_appt(s: AsyncSession, appt_id: uuid.UUID, lock: bool = False) -> Appointment:
    q = select(Appointment).where(Appointment.id == appt_id)
    if lock:
        q = q.with_for_update()
    a = (await s.execute(q)).scalar_one_or_none()
    if a is None:
        raise NotFound("Appointment not found")
    return a


async def _idem_replay(s: AsyncSession, key: str | None) -> JSONResponse | None:
    if not key:
        return None
    row = await s.get(IdempotencyKey, key)
    if row and row.created_at > utcnow() - IDEMPOTENCY_TTL:
        return JSONResponse(row.response, status_code=row.status_code, headers={"idempotent-replay": "true"})
    if row:  # expired: forget it
        await s.delete(row)
        await s.flush()
    return None


async def _commit_or_conflict(s: AsyncSession, key: str | None = None) -> JSONResponse | None:
    """Commit; a unique-index race becomes 409 DB_CONFLICT (or a replay if a twin request stored the key)."""
    try:
        await s.commit()
    except IntegrityError as e:
        return await _race(s, key, e)
    return None


async def _race(s: AsyncSession, key: str | None, e: IntegrityError) -> JSONResponse:
    await s.rollback()
    replay = await _idem_replay(s, key)
    if replay is not None:
        return replay
    raise Conflict("The slot was just booked by someone else") from e


async def offer_slot(s: AsyncSession, department_code: str, doctor_id, slot_start: datetime | None,
                     exclude: uuid.UUID | None = None) -> WaitingList | None:
    """Offer a released slot to the first matching waiting-list entry (APP-2). Caller commits."""
    if slot_start is None or doctor_id is None or slot_start <= utcnow():
        return None
    q = (select(WaitingList)
         .where(WaitingList.status == "waiting", WaitingList.department_code == department_code,
                or_(WaitingList.doctor_id.is_(None), WaitingList.doctor_id == doctor_id),
                or_(WaitingList.preferred_date.is_(None), WaitingList.preferred_date == slot_start.date()))
         .order_by(WaitingList.created_at).limit(1).with_for_update(skip_locked=True))
    if exclude is not None:
        q = q.where(WaitingList.id != exclude)
    w = (await s.execute(q)).scalar_one_or_none()
    if w is None:
        return None
    w.status, w.offered_slot_start, w.offered_doctor_id = "offered", slot_start, doctor_id
    w.offer_expires_at = utcnow() + OFFER_TTL
    await publish_event(s, "WaitlistSlotOffered", {
        "waitlist_id": str(w.id), "patient_id": str(w.patient_id), "slot_start": slot_start,
        "doctor_id": str(doctor_id), "offer_expires_at": w.offer_expires_at}, patient_id=w.patient_id)
    return w


def _record_booked(a: Appointment) -> None:
    M.appointments_booked.add(1, {"channel": a.channel, "department": a.department_code})
    log.info("appointment.booked", extra={"appointment_id": str(a.id), "department": a.department_code,
                                          "channel": a.channel})


async def _new_booking(s: AsyncSession, caller: Caller, patient_id: uuid.UUID, sd: SlotDef,
                       channel: str) -> Appointment:
    a = Appointment(patient_id=patient_id, doctor_id=uuid.UUID(sd.doctor_id),
                    department_id=uuid.UUID(sd.department_id) if sd.department_id else None,
                    department_code=sd.department_code, slot_id=uuid.UUID(sd.slot_id) if sd.slot_id else None,
                    slot_start=sd.start, type="scheduled", status="booked", channel=channel, version=1)
    s.add(a)
    await s.flush()  # assigns code_no; a concurrent twin raises IntegrityError here or at commit
    await publish_event(s, "AppointmentBooked", {
        "appointment_id": str(a.id), "patient_id": str(a.patient_id), "doctor_id": str(a.doctor_id),
        "department_code": a.department_code, "slot_start": a.slot_start, "channel": a.channel},
        patient_id=a.patient_id)
    await audit(s, caller, "create", "appointment", a.id, patient_id=a.patient_id)
    return a


# ---------------------------------------------------------------- free-slot search
@router.get("/appointments/slots")
async def search_slots(department: str | None = None, doctor_id: uuid.UUID | None = None,
                       date_: date | None = Query(None, alias="date"),
                       caller: Caller = Depends(require_role("patient", "receptionist", "system")),
                       s: AsyncSession = Depends(SessionDep), ctx: ServiceContext = Depends(CtxDep)):
    if not department and not doctor_id:
        raise ValidationFailed("department or doctor_id is required")
    day = date_ or utcnow().date()
    defs = await _catalog(ctx).slots(ctx.extra["doctor_staff"], day=day, department=department,
                                     doctor_id=str(doctor_id) if doctor_id else None)
    start = datetime.combine(day, time(0), tzinfo=UTC)
    q = select(Appointment.doctor_id, Appointment.slot_start).where(
        Appointment.status.in_(ACTIVE_STATUSES), Appointment.slot_start >= start,
        Appointment.slot_start < start + timedelta(days=1))
    if doctor_id:
        q = q.where(Appointment.doctor_id == doctor_id)
    elif department:
        q = q.where(Appointment.department_code == department.upper())
    booked = {(str(d), to_utc(st)) for d, st in (await s.execute(q)).all()}
    now = utcnow()
    items = [d.out() for d in free_slots(defs, booked) if d.start > now]
    return {"date": day.isoformat(), "items": items}


# ---------------------------------------------------------------- booking
@router.post("/appointments", status_code=201)
async def book(body: BookIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=100),
               caller: Caller = Depends(require_role("patient", "receptionist", "system")),
               s: AsyncSession = Depends(SessionDep), ctx: ServiceContext = Depends(CtxDep)):
    _scope(caller, body.patient_id)
    replay = await _idem_replay(s, idempotency_key)
    if replay is not None:
        return replay
    if to_utc(body.slot_start) <= utcnow():
        raise ValidationFailed("slot_start must be in the future")
    sd = await _slot_or_reject(ctx, body.doctor_id, body.slot_start)
    channel = body.channel or DEFAULT_CHANNEL.get(caller.role, "reception")
    try:
        a = await _new_booking(s, caller, body.patient_id, sd, channel)
    except IntegrityError as e:
        return await _race(s, idempotency_key, e)
    out = appt_out(a)
    if idempotency_key:
        s.add(IdempotencyKey(key=idempotency_key, status_code=201, response=out))
    replay = await _commit_or_conflict(s, idempotency_key)
    if replay is not None:
        return replay
    _record_booked(a)
    return JSONResponse(out, status_code=201)


@router.get("/appointments/{appt_id}")
async def get_appointment(appt_id: uuid.UUID,
                          caller: Caller = Depends(require_role("patient", "receptionist", "doctor", "nurse",
                                                                "billing_officer", "admin", "system")),
                          s: AsyncSession = Depends(SessionDep)):
    a = await _get_appt(s, appt_id)
    _scope(caller, a.patient_id)
    await audit(s, caller, "read", "appointment", a.id, patient_id=a.patient_id, commit=True)
    return appt_out(a)


@router.get("/appointments")
async def list_appointments(patient_id: uuid.UUID | None = None, doctor_id: uuid.UUID | None = None,
                            date_: date | None = Query(None, alias="date"), status: str | None = None,
                            page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                            caller: Caller = Depends(require_role("patient", "receptionist", "doctor", "nurse",
                                                                  "admin", "system")),
                            s: AsyncSession = Depends(SessionDep)):
    if caller.role == "patient":
        if patient_id is None:
            patient_id = uuid.UUID(str(caller.patient_id)) if caller.patient_id else None
        _scope(caller, patient_id)
    conds = []
    if patient_id:
        conds.append(Appointment.patient_id == patient_id)
    if doctor_id:
        conds.append(Appointment.doctor_id == doctor_id)
    if status:
        conds.append(Appointment.status == status)
    if date_:
        start = datetime.combine(date_, time(0), tzinfo=UTC)
        when = func.coalesce(Appointment.slot_start, Appointment.checked_in_at, Appointment.created_at)
        conds += [when >= start, when < start + timedelta(days=1)]
    total = (await s.execute(select(func.count()).select_from(Appointment).where(*conds))).scalar_one()
    rows = (await s.execute(select(Appointment).where(*conds)
                            .order_by(Appointment.slot_start.desc().nulls_last(), Appointment.created_at.desc())
                            .offset((page - 1) * page_size).limit(page_size))).scalars().all()
    await audit(s, caller, "list", "appointment", patient_id or "query", patient_id=patient_id, commit=True)
    return {"items": [appt_out(a) for a in rows], "page": page, "page_size": page_size, "total": total}


@router.put("/appointments/{appt_id}")
async def reschedule(appt_id: uuid.UUID, body: RescheduleIn,
                     caller: Caller = Depends(require_role("patient", "receptionist")),
                     s: AsyncSession = Depends(SessionDep), ctx: ServiceContext = Depends(CtxDep)):
    a = await _get_appt(s, appt_id, lock=True)
    _scope(caller, a.patient_id)
    if a.version != body.version:
        raise Conflict("Appointment was modified; reload and retry (version mismatch)")
    if a.status != "booked":
        raise Conflict(f"Cannot reschedule an appointment in status '{a.status}'")
    if to_utc(body.slot_start) <= utcnow():
        raise ValidationFailed("slot_start must be in the future")
    sd = await _slot_or_reject(ctx, body.doctor_id or a.doctor_id, body.slot_start)
    old_start, old_doctor, old_dept = a.slot_start, a.doctor_id, a.department_code
    a.doctor_id, a.slot_start, a.department_code = uuid.UUID(sd.doctor_id), sd.start, sd.department_code
    a.department_id = uuid.UUID(sd.department_id) if sd.department_id else a.department_id
    a.slot_id = uuid.UUID(sd.slot_id) if sd.slot_id else None
    a.version += 1
    await publish_event(s, "AppointmentRescheduled", {
        "appointment_id": str(a.id), "patient_id": str(a.patient_id), "doctor_id": str(a.doctor_id),
        "old_slot_start": old_start, "new_slot_start": a.slot_start}, patient_id=a.patient_id)
    await audit(s, caller, "update", "appointment", a.id, patient_id=a.patient_id)
    try:
        await s.flush()
    except IntegrityError as e:
        await s.rollback()
        raise Conflict("The new slot was just booked by someone else") from e
    await offer_slot(s, old_dept, old_doctor, old_start)
    await _commit_or_conflict(s)
    return appt_out(a)


@router.post("/appointments/{appt_id}/cancel")
async def cancel(appt_id: uuid.UUID, body: CancelIn | None = None,
                 caller: Caller = Depends(require_role("patient", "receptionist", "system")),
                 s: AsyncSession = Depends(SessionDep)):
    a = await _get_appt(s, appt_id, lock=True)
    _scope(caller, a.patient_id)
    if a.status != "booked":
        raise Conflict(f"Cannot cancel an appointment in status '{a.status}'")
    a.status, a.cancel_reason, a.version = "cancelled", (body.reason if body else None), a.version + 1
    reason_code = "patient_request" if caller.role in ("patient", "system") else "staff_request"
    await publish_event(s, "AppointmentCancelled", {
        "appointment_id": str(a.id), "patient_id": str(a.patient_id), "doctor_id": str(a.doctor_id),
        "slot_start": a.slot_start, "reason_code": reason_code}, patient_id=a.patient_id)
    await audit(s, caller, "cancel", "appointment", a.id, patient_id=a.patient_id)
    offered = await offer_slot(s, a.department_code, a.doctor_id, a.slot_start)
    await s.commit()
    return {**appt_out(a), "waitlist_offer_id": str(offered.id) if offered else None}


@router.post("/appointments/{appt_id}/checkin")
async def checkin(appt_id: uuid.UUID, caller: Caller = Depends(require_role("receptionist")),
                  s: AsyncSession = Depends(SessionDep)):
    a = await _get_appt(s, appt_id, lock=True)
    if a.status != "booked":
        raise Conflict(f"Cannot check in an appointment in status '{a.status}'")
    a.status, a.checked_in_at, a.version = "checked_in", utcnow(), a.version + 1
    await publish_event(s, "PatientCheckedIn", {
        "appointment_id": str(a.id), "patient_id": str(a.patient_id), "doctor_id": str(a.doctor_id),
        "department_code": a.department_code, "checked_in_at": a.checked_in_at, "type": "scheduled"},
        patient_id=a.patient_id)
    await audit(s, caller, "checkin", "appointment", a.id, patient_id=a.patient_id)
    await s.commit()
    return appt_out(a)


@router.post("/appointments/walk-in", status_code=201)
async def walk_in(body: WalkInIn,
                  idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=100),
                  caller: Caller = Depends(require_role("receptionist")), s: AsyncSession = Depends(SessionDep)):
    replay = await _idem_replay(s, idempotency_key)
    if replay is not None:
        return replay
    now = utcnow()
    a = Appointment(patient_id=body.patient_id, doctor_id=body.doctor_id, department_code=body.department_code.upper(),
                    type="walk_in", status="checked_in", channel="reception", checked_in_at=now, version=1)
    s.add(a)
    await s.flush()
    await publish_event(s, "PatientCheckedIn", {
        "appointment_id": str(a.id), "patient_id": str(a.patient_id),
        "doctor_id": str(a.doctor_id) if a.doctor_id else None, "department_code": a.department_code,
        "checked_in_at": now, "type": "walk_in"}, patient_id=a.patient_id)
    await audit(s, caller, "create", "appointment", a.id, patient_id=a.patient_id)
    out = appt_out(a)
    if idempotency_key:
        s.add(IdempotencyKey(key=idempotency_key, status_code=201, response=out))
    replay = await _commit_or_conflict(s, idempotency_key)
    return replay if replay is not None else JSONResponse(out, status_code=201)


@router.post("/appointments/{appt_id}/start")
async def start_consultation(appt_id: uuid.UUID, caller: Caller = Depends(require_role("doctor")),
                             s: AsyncSession = Depends(SessionDep)):
    a = await _get_appt(s, appt_id, lock=True)
    if a.status != "checked_in" or a.checked_in_at is None:
        raise Conflict("Patient is not checked in")
    if a.consultation_started_at is not None:
        raise Conflict("Consultation already started")
    a.consultation_started_at, a.version = utcnow(), a.version + 1
    wait_ms = max((a.consultation_started_at - a.checked_in_at).total_seconds() * 1000, 0.0)
    await audit(s, caller, "start", "appointment", a.id, patient_id=a.patient_id)
    await s.commit()
    M.opd_wait_ms.record(wait_ms, {"department": a.department_code})
    return {**appt_out(a), "wait_ms": round(wait_ms, 1)}


@router.post("/appointments/{appt_id}/no-show")
async def no_show(appt_id: uuid.UUID, caller: Caller = Depends(require_role("receptionist", "system")),
                  s: AsyncSession = Depends(SessionDep)):
    a = await _get_appt(s, appt_id, lock=True)
    if a.status != "booked":
        raise Conflict(f"Cannot mark no-show for status '{a.status}'")
    a.status, a.version = "no_show", a.version + 1
    await publish_event(s, "AppointmentNoShow", {"appointment_id": str(a.id),
                                                 "department_code": a.department_code})
    await audit(s, caller, "no_show", "appointment", a.id, patient_id=a.patient_id)
    await s.commit()
    M.appointments_noshow.add(1, {"department": a.department_code})
    return appt_out(a)


# ---------------------------------------------------------------- waiting list
@router.post("/waiting-list", status_code=201)
async def join_waiting_list(body: WaitlistIn, caller: Caller = Depends(require_role("patient", "receptionist")),
                            s: AsyncSession = Depends(SessionDep)):
    _scope(caller, body.patient_id)
    w = WaitingList(patient_id=body.patient_id, department_code=body.department_code.upper(),
                    doctor_id=body.doctor_id, preferred_date=body.preferred_date, status="waiting")
    s.add(w)
    await s.flush()
    await audit(s, caller, "create", "waiting_list", w.id, patient_id=w.patient_id)
    await s.commit()
    return wl_out(w)


@router.get("/waiting-list")
async def list_waiting_list(patient_id: uuid.UUID | None = None, status: str | None = None,
                            caller: Caller = Depends(require_role("patient", "receptionist", "admin")),
                            s: AsyncSession = Depends(SessionDep)):
    if caller.role == "patient":
        patient_id = patient_id or (uuid.UUID(str(caller.patient_id)) if caller.patient_id else None)
        _scope(caller, patient_id)
    q = select(WaitingList)
    if patient_id:
        q = q.where(WaitingList.patient_id == patient_id)
    if status:
        q = q.where(WaitingList.status == status)
    rows = (await s.execute(q.order_by(WaitingList.created_at).limit(200))).scalars().all()
    await audit(s, caller, "list", "waiting_list", patient_id or "query", patient_id=patient_id, commit=True)
    return {"items": [wl_out(w) for w in rows]}


@router.post("/waiting-list/{wl_id}/accept", status_code=201)
async def accept_offer(wl_id: uuid.UUID, caller: Caller = Depends(require_role("patient", "receptionist")),
                       s: AsyncSession = Depends(SessionDep)):
    w = (await s.execute(select(WaitingList).where(WaitingList.id == wl_id).with_for_update())).scalar_one_or_none()
    if w is None:
        raise NotFound("Waiting-list entry not found")
    _scope(caller, w.patient_id)
    if w.status != "offered" or w.offered_slot_start is None or w.offered_doctor_id is None:
        raise Conflict(f"No open offer (status '{w.status}')")
    if w.offer_expires_at and w.offer_expires_at <= utcnow():
        w.status = "expired"
        await s.commit()
        raise Conflict("The offer has expired")
    sd = SlotDef(slot_id=None, doctor_id=str(w.offered_doctor_id), department_id=None,
                 department_code=w.department_code, start=w.offered_slot_start, end=None)
    try:
        a = await _new_booking(s, caller, w.patient_id, sd, DEFAULT_CHANNEL.get(caller.role, "reception"))
    except IntegrityError as e:
        await _race(s, None, e)
    w.status, w.appointment_id = "accepted", a.id
    await _commit_or_conflict(s)
    _record_booked(a)
    return appt_out(a)


# ---------------------------------------------------------------- stats (no patient data)
@router.get("/stats/waits")
async def wait_stats_by_department(date_: date | None = Query(None, alias="date"),
                                   caller: Caller = Depends(require_role("admin", "system")),
                                   s: AsyncSession = Depends(SessionDep)):
    day = date_ or utcnow().date()
    start = datetime.combine(day, time(0), tzinfo=UTC)
    when = func.coalesce(Appointment.slot_start, Appointment.checked_in_at, Appointment.created_at)
    rows = (await s.execute(select(Appointment.department_code, Appointment.type, Appointment.status,
                                   Appointment.checked_in_at, Appointment.consultation_started_at)
                            .where(when >= start, when < start + timedelta(days=1)))).all()
    depts: dict[str, dict] = {}
    for code, typ, status, cin, started in rows:
        d = depts.setdefault(code, {"booked": 0, "walk_ins": 0, "no_shows": 0, "cancelled": 0, "waits": []})
        if typ == "walk_in":
            d["walk_ins"] += 1
        elif status == "cancelled":
            d["cancelled"] += 1
        else:
            d["booked"] += 1
        if status == "no_show":
            d["no_shows"] += 1
        if cin and started:
            d["waits"].append(max((started - cin).total_seconds() * 1000, 0.0))
    items = []
    for code in sorted(depts):
        d = depts[code]
        items.append({"department_code": code, "booked": d["booked"], "walk_ins": d["walk_ins"],
                      "cancelled": d["cancelled"], "no_shows": d["no_shows"],
                      "no_show_rate": no_show_rate(d["no_shows"], d["booked"]),
                      "consultations": len(d["waits"]), **wait_stats(d["waits"])})
    return {"date": day.isoformat(), "items": items}
