"""Doctor & Staff REST API v1 (docs/03 §3)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Department, Doctor, Slot, WeeklySchedule
from app.domain import ScheduleRule, generate_slot_times
from sh_common.app import SessionDep
from sh_common.auth import ALL_ROLES, Caller, public, require_role
from sh_common.errors import Conflict, NotFound, ValidationFailed

router = APIRouter(prefix="/v1", tags=["doctor-staff"])
ANY = require_role(*ALL_ROLES)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DepartmentIn(_In):
    code: str = Field(min_length=2, max_length=10)
    name: str = Field(min_length=2, max_length=80)
    block: str | None = None
    is_public: bool = True


class DoctorIn(_In):
    name: str = Field(min_length=2, max_length=120)
    department_code: str
    staff_id: str | None = None
    specialty: str | None = None
    consultation_fee: Decimal = Decimal("500.00")


class ScheduleIn(_In):
    weekday: int = Field(ge=0, le=6)
    start_time: time
    end_time: time
    slot_minutes: int = Field(default=15, ge=5, le=120)


class GenerateIn(_In):
    doctor_id: uuid.UUID
    from_date: date
    to_date: date


class SlotIn(_In):
    doctor_id: uuid.UUID
    start: datetime
    minutes: int = Field(default=15, ge=5, le=120)


class BlockIn(_In):
    blocked: bool
    reason: str | None = Field(default=None, max_length=120)


def dept_out(d: Department) -> dict:
    return {"id": str(d.id), "code": d.code, "name": d.name, "block": d.block, "is_public": d.is_public}


def doctor_out(d: Doctor, dept: Department | None = None) -> dict:
    return {"id": str(d.id), "staff_id": d.staff_id, "name": d.name, "department_id": str(d.department_id),
            "department_code": dept.code if dept else None, "specialty": d.specialty,
            "consultation_fee": str(d.consultation_fee), "is_active": d.is_active}


def slot_out(s: Slot, dept_code: str | None = None) -> dict:
    return {"id": str(s.id), "doctor_id": str(s.doctor_id), "department_id": str(s.department_id),
            "department_code": dept_code, "start": s.start.isoformat(), "end": s.end.isoformat(),
            "blocked": s.blocked, "display_status": s.display_status}


async def _dept_by_code(s: AsyncSession, code: str) -> Department:
    d = (await s.execute(select(Department).where(Department.code == code.upper()))).scalar_one_or_none()
    if d is None:
        raise NotFound(f"Department {code} not found")
    return d


@router.get("/departments", dependencies=[Depends(public())])
async def list_departments(s: AsyncSession = Depends(SessionDep)):
    rows = (await s.execute(select(Department).where(Department.is_public).order_by(Department.code))).scalars()
    return {"items": [dept_out(d) for d in rows]}


@router.post("/departments", status_code=201)
async def create_department(body: DepartmentIn, caller: Caller = Depends(require_role("admin")),
                            s: AsyncSession = Depends(SessionDep)):
    if (await s.execute(select(Department).where(Department.code == body.code.upper()))).first():
        raise Conflict("Department code exists")
    d = Department(code=body.code.upper(), name=body.name, block=body.block, is_public=body.is_public)
    s.add(d)
    await s.commit()
    return dept_out(d)


@router.get("/doctors")
async def list_doctors(department: str | None = None, page: int = Query(1, ge=1),
                       page_size: int = Query(20, ge=1, le=100), caller: Caller = Depends(ANY),
                       s: AsyncSession = Depends(SessionDep)):
    q = select(Doctor, Department).join(Department, Doctor.department_id == Department.id).where(Doctor.is_active)
    if department:
        q = q.where(Department.code == department.upper())
    rows = (await s.execute(q.order_by(Doctor.name))).all()
    items = [doctor_out(d, dep) for d, dep in rows]
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "page": page, "page_size": page_size, "total": len(items)}


@router.post("/doctors", status_code=201)
async def create_doctor(body: DoctorIn, caller: Caller = Depends(require_role("admin")),
                        s: AsyncSession = Depends(SessionDep)):
    dept = await _dept_by_code(s, body.department_code)
    d = Doctor(name=body.name, department_id=dept.id, staff_id=body.staff_id, specialty=body.specialty,
               consultation_fee=body.consultation_fee)
    s.add(d)
    await s.commit()
    return doctor_out(d, dept)


@router.get("/doctors/{doctor_id}")
async def get_doctor(doctor_id: uuid.UUID, caller: Caller = Depends(ANY), s: AsyncSession = Depends(SessionDep)):
    d = await s.get(Doctor, doctor_id)
    if d is None:
        raise NotFound("Doctor not found")
    return doctor_out(d, await s.get(Department, d.department_id))


@router.put("/doctors/{doctor_id}/schedule")
async def set_schedule(doctor_id: uuid.UUID, body: list[ScheduleIn], caller: Caller = Depends(require_role("admin")),
                       s: AsyncSession = Depends(SessionDep)):
    if await s.get(Doctor, doctor_id) is None:
        raise NotFound("Doctor not found")
    for row in (await s.execute(select(WeeklySchedule).where(WeeklySchedule.doctor_id == doctor_id))).scalars():
        await s.delete(row)
    for r in body:
        if r.end_time <= r.start_time:
            raise ValidationFailed("end_time must be after start_time")
        s.add(WeeklySchedule(doctor_id=doctor_id, weekday=r.weekday, start_time=r.start_time,
                             end_time=r.end_time, slot_minutes=r.slot_minutes))
    await s.commit()
    return {"doctor_id": str(doctor_id), "rules": len(body)}


@router.post("/slots/generate")
async def generate(body: GenerateIn, caller: Caller = Depends(require_role("admin")),
                   s: AsyncSession = Depends(SessionDep)):
    doc = await s.get(Doctor, body.doctor_id)
    if doc is None:
        raise NotFound("Doctor not found")
    if (body.to_date - body.from_date).days > 92:
        raise ValidationFailed("Range too large (max 92 days)")
    rules = [ScheduleRule(r.weekday, r.start_time, r.end_time, r.slot_minutes) for r in
             (await s.execute(select(WeeklySchedule).where(WeeklySchedule.doctor_id == doc.id))).scalars()]
    existing = {r for r in (await s.execute(select(Slot.start).where(Slot.doctor_id == doc.id))).scalars()}
    created = 0
    for start, end in generate_slot_times(rules, body.from_date, body.to_date):
        if start not in existing:
            s.add(Slot(doctor_id=doc.id, department_id=doc.department_id, start=start, end=end))
            created += 1
    await s.commit()
    return {"doctor_id": str(doc.id), "created": created}


@router.post("/slots", status_code=201)
async def create_slot(body: SlotIn, caller: Caller = Depends(require_role("admin")),
                      s: AsyncSession = Depends(SessionDep)):
    doc = await s.get(Doctor, body.doctor_id)
    if doc is None:
        raise NotFound("Doctor not found")
    start = body.start if body.start.tzinfo else body.start.replace(tzinfo=UTC)
    if (await s.execute(select(Slot).where(Slot.doctor_id == doc.id, Slot.start == start))).first():
        raise Conflict("Slot exists")
    slot = Slot(doctor_id=doc.id, department_id=doc.department_id, start=start,
                end=start + timedelta(minutes=body.minutes))
    s.add(slot)
    await s.commit()
    return slot_out(slot)


@router.get("/slots")
async def query_slots(department: str | None = None, date_: date | None = Query(None, alias="date"),
                      doctor_id: uuid.UUID | None = None, from_: datetime | None = Query(None, alias="from"),
                      to: datetime | None = None, caller: Caller = Depends(ANY),
                      s: AsyncSession = Depends(SessionDep)):
    q = select(Slot, Department.code).join(Department, Slot.department_id == Department.id).where(~Slot.blocked)
    if department:
        q = q.where(Department.code == department.upper())
    if doctor_id:
        q = q.where(Slot.doctor_id == doctor_id)
    if date_:
        day = datetime.combine(date_, time(0), tzinfo=UTC)
        q = q.where(Slot.start >= day, Slot.start < day + timedelta(days=1))
    if from_:
        q = q.where(Slot.start >= from_)
    if to:
        q = q.where(Slot.start < to)
    rows = (await s.execute(q.order_by(Slot.start).limit(500))).all()
    return {"items": [slot_out(sl, code) for sl, code in rows]}


@router.get("/doctors/{doctor_id}/slots")
async def doctor_slots(doctor_id: uuid.UUID, date_: date | None = Query(None, alias="date"),
                       caller: Caller = Depends(ANY), s: AsyncSession = Depends(SessionDep)):
    return await query_slots(department=None, date_=date_, doctor_id=doctor_id, from_=None, to=None,
                             caller=caller, s=s)


@router.put("/slots/{slot_id}/block")
async def block_slot(slot_id: uuid.UUID, body: BlockIn, caller: Caller = Depends(require_role("admin", "receptionist")),
                     s: AsyncSession = Depends(SessionDep)):
    slot = await s.get(Slot, slot_id)
    if slot is None:
        raise NotFound("Slot not found")
    if body.blocked and slot.display_status == "booked":
        raise Conflict("Slot is booked; cancel the appointment first")
    slot.blocked, slot.block_reason = body.blocked, body.reason
    await s.commit()
    return slot_out(slot)
