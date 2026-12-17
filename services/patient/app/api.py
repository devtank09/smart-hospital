"""Patient REST API v1 (docs/03 §2; PAT-1, PAT-2)."""

from __future__ import annotations

import logging
import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Consent, ContactHistory, Patient
from app.domain import (
    CONSENT_TYPES,
    CONTACT_FIELDS,
    HASHED_HISTORY_FIELDS,
    REQUIRED_CONSENTS,
    dedup_key,
    format_mrn,
    hash_value,
    normalize_phone,
    project,
    view_for,
)
from sh_common.app import SessionDep
from sh_common.audit import audit
from sh_common.auth import Caller, require_role
from sh_common.errors import Forbidden, NotFound, PatientDuplicate, ValidationFailed
from sh_common.outbox import publish_event
from sh_common.privacy import mask_email, mask_phone, patient_ref

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["patient"])

READ_ROLES = ("patient", "receptionist", "doctor", "nurse", "admin", "lab_technician", "pharmacist",
              "billing_officer", "system")
EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
ConsentType = Literal["treatment", "data_processing", "ai_assistance", "reminders"]
PURPOSES = ("treatment", "billing", "operations")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ConsentIn(_In):
    type: ConsentType
    granted: bool


class PatientIn(_In):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    dob: date
    sex: Literal["female", "male", "other", "unknown"]
    phone: str = Field(min_length=5, max_length=24)
    email: str | None = Field(default=None, max_length=120, pattern=EMAIL_RE)
    address: str | None = Field(default=None, max_length=255)
    insurance_provider: str | None = Field(default=None, max_length=80)
    insurance_id: str | None = Field(default=None, max_length=60)
    preferred_language: str = Field(default="en", min_length=2, max_length=10)
    reminder_channel: Literal["sms", "email"] = "sms"
    consents: list[ConsentIn] = Field(default_factory=list, max_length=10)

    @field_validator("dob")
    @classmethod
    def _dob(cls, v: date) -> date:
        if v > date.today():
            raise ValueError("dob cannot be in the future")
        return v


class PatientUpdate(_In):
    first_name: str | None = Field(default=None, min_length=1, max_length=80)
    last_name: str | None = Field(default=None, min_length=1, max_length=80)
    dob: date | None = None
    sex: Literal["female", "male", "other", "unknown"] | None = None
    phone: str | None = Field(default=None, min_length=5, max_length=24)
    email: str | None = Field(default=None, max_length=120, pattern=EMAIL_RE)
    address: str | None = Field(default=None, max_length=255)
    insurance_provider: str | None = Field(default=None, max_length=80)
    insurance_id: str | None = Field(default=None, max_length=60)
    preferred_language: str | None = Field(default=None, min_length=2, max_length=10)
    reminder_channel: Literal["sms", "email"] | None = None


def _settings(request: Request):
    return request.app.state.ctx.settings


def _purpose(request: Request, caller: Caller) -> str:
    p = (request.headers.get("x-purpose") or "").strip().lower()
    return p if p in PURPOSES else caller.purpose


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def patient_out(p: Patient) -> dict:
    return {"id": str(p.id), "mrn": p.mrn, "first_name": p.first_name, "last_name": p.last_name,
            "dob": p.dob.isoformat(), "sex": p.sex, "phone": p.phone, "email": p.email, "address": p.address,
            "insurance_provider": p.insurance_provider, "insurance_id": p.insurance_id,
            "preferred_language": p.preferred_language, "reminder_channel": p.reminder_channel,
            "is_active": p.is_active, "created_at": p.created_at.isoformat() if p.created_at else None}


def consent_out(c: Consent) -> dict:
    return {"type": c.type, "granted": c.granted, "granted_at": c.granted_at.isoformat(),
            "recorded_by": c.recorded_by}


def _phone(raw: str, request: Request) -> str:
    try:
        return normalize_phone(raw, _settings(request).default_phone_country_code)
    except ValueError as e:
        raise ValidationFailed("Invalid phone number", details=[{"field": "phone", "issue": "invalid"}]) from e


def _duplicate(existing_id) -> PatientDuplicate:
    return PatientDuplicate("A patient with the same name, date of birth and phone already exists",
                            details=[{"field": "patient_id", "patient_id": str(existing_id),
                                      "issue": "duplicate"}])


async def _check_scope(s: AsyncSession, request: Request, caller: Caller, patient_id: uuid.UUID,
                       action: str, resource_type: str = "patient") -> None:
    """Patient-scope check; a denial writes an audit row with outcome=denied (T2)."""
    try:
        caller.assert_patient_scope(patient_id)
    except Forbidden:
        await audit(s, caller, action, resource_type, patient_id, patient_id=patient_id, outcome="denied",
                    purpose=_purpose(request, caller), source_ip=_ip(request), commit=True)
        raise


async def _get(s: AsyncSession, patient_id: uuid.UUID) -> Patient:
    p = await s.get(Patient, patient_id)
    if p is None:
        raise NotFound("Patient not found")
    return p


async def _current_consents(s: AsyncSession, patient_id: uuid.UUID) -> list[Consent]:
    rows = (await s.execute(select(Consent).where(Consent.patient_id == patient_id)
                            .order_by(Consent.granted_at, Consent.created_at))).scalars().all()
    latest: dict[str, Consent] = {}
    for c in rows:
        latest[c.type] = c
    return [latest[t] for t in CONSENT_TYPES if t in latest]


@router.post("/patients", status_code=201)
async def register_patient(body: PatientIn, request: Request,
                           caller: Caller = Depends(require_role("receptionist", "admin")),
                           s: AsyncSession = Depends(SessionDep)):
    consents = {c.type: c.granted for c in body.consents}
    missing = [t for t in REQUIRED_CONSENTS if not consents.get(t)]
    if missing:
        raise ValidationFailed("Required consents not granted",
                               details=[{"field": "consents", "issue": f"{t} consent required"} for t in missing])
    phone = _phone(body.phone, request)
    key = dedup_key(body.first_name, body.last_name, body.dob, phone, _settings(request).patient_ref_hmac_key)
    existing = (await s.execute(select(Patient.id).where(Patient.dedup_key == key))).scalar_one_or_none()
    if existing is not None:
        log.info("patient.duplicate", extra={"patient_ref": patient_ref(existing), "result": "rejected"})
        raise _duplicate(existing)
    p = Patient(first_name=body.first_name, last_name=body.last_name, dob=body.dob, sex=body.sex, phone=phone,
                email=body.email, address=body.address, insurance_provider=body.insurance_provider,
                insurance_id=body.insurance_id, preferred_language=body.preferred_language,
                reminder_channel=body.reminder_channel, dedup_key=key)
    s.add(p)
    try:
        await s.flush()
    except IntegrityError:
        await s.rollback()
        existing = (await s.execute(select(Patient.id).where(Patient.dedup_key == key))).scalar_one_or_none()
        if existing is None:
            raise
        raise _duplicate(existing) from None
    p.mrn = format_mrn(p.mrn_no)
    for t, granted in consents.items():
        s.add(Consent(patient_id=p.id, type=t, granted=granted, recorded_by=caller.actor_id[:80]))
    await audit(s, caller, "create", "patient", p.id, patient_id=p.id, purpose=_purpose(request, caller),
                source_ip=_ip(request))
    await publish_event(s, "PatientRegistered", {"patient_id": str(p.id), "mrn": p.mrn}, patient_id=p.id)
    await s.commit()
    log.info("patient.registered", extra={"patient_ref": patient_ref(p.id), "resource_id": str(p.id)})
    return patient_out(p) | {"consents": [{"type": t, "granted": g} for t, g in consents.items()]}


@router.get("/patients")
async def search_patients(request: Request, query: str | None = None, dob: str | None = None,
                          phone: str | None = None, page: int = Query(1, ge=1),
                          page_size: int = Query(20, ge=1, le=100),
                          caller: Caller = Depends(require_role("receptionist", "doctor", "nurse", "admin")),
                          s: AsyncSession = Depends(SessionDep)):
    conds = []
    if query and query.strip():
        for tok in query.strip().split()[:5]:
            like = f"%{tok.replace('%', '').replace('_', '')}%"
            conds.append(or_(Patient.first_name.ilike(like), Patient.last_name.ilike(like),
                             Patient.mrn.ilike(like)))
    if dob and dob.strip():
        try:
            conds.append(Patient.dob == date.fromisoformat(dob.strip()))
        except ValueError as e:
            raise ValidationFailed("Invalid dob", details=[{"field": "dob", "issue": "expected YYYY-MM-DD"}]) from e
    if phone and phone.strip():
        conds.append(Patient.phone == _phone(phone, request))
    total = (await s.execute(select(func.count()).select_from(Patient).where(*conds))).scalar_one()
    rows = (await s.execute(select(Patient).where(*conds).order_by(Patient.last_name, Patient.first_name,
                                                                    Patient.mrn_no)
                            .offset((page - 1) * page_size).limit(page_size))).scalars().all()
    purpose = _purpose(request, caller)
    for p in rows:
        await audit(s, caller, "read", "patient", p.id, patient_id=p.id, purpose=purpose, source_ip=_ip(request))
    await s.commit()
    return {"items": [patient_out(p) for p in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/patients/{patient_id}")
async def get_patient(patient_id: uuid.UUID, request: Request, view: Literal["full", "minimal"] = "full",
                      caller: Caller = Depends(require_role(*READ_ROLES)), s: AsyncSession = Depends(SessionDep)):
    await _check_scope(s, request, caller, patient_id, "read")
    p = await _get(s, patient_id)
    eff = "minimal" if caller.role == "system" else view_for(caller.role, view)
    await audit(s, caller, "read", "patient", p.id, patient_id=p.id, purpose=_purpose(request, caller),
                source_ip=_ip(request))
    await s.commit()
    return project(patient_out(p), eff, caller.role)


@router.put("/patients/{patient_id}")
async def update_patient(patient_id: uuid.UUID, body: PatientUpdate, request: Request,
                         caller: Caller = Depends(require_role("patient", "receptionist", "admin")),
                         s: AsyncSession = Depends(SessionDep)):
    await _check_scope(s, request, caller, patient_id, "update")
    changes = body.model_dump(exclude_unset=True)
    if caller.role == "patient" and set(changes) - set(CONTACT_FIELDS):
        await audit(s, caller, "update", "patient", patient_id, patient_id=patient_id, outcome="denied",
                    purpose=_purpose(request, caller), source_ip=_ip(request), commit=True)
        raise Forbidden("Patients may only update their contact details")
    p = await _get(s, patient_id)
    if "phone" in changes:
        if changes["phone"] is None:
            raise ValidationFailed("phone cannot be empty", details=[{"field": "phone", "issue": "required"}])
        changes["phone"] = _phone(changes["phone"], request)
    for f in ("first_name", "last_name", "dob", "sex", "preferred_language", "reminder_channel"):
        if f in changes and changes[f] is None:
            raise ValidationFailed(f"{f} cannot be empty", details=[{"field": f, "issue": "required"}])
    key = _settings(request).patient_ref_hmac_key
    changed: list[str] = []
    for field, new in changes.items():
        old = getattr(p, field)
        if old == new:
            continue
        if field in CONTACT_FIELDS:
            s.add(ContactHistory(patient_id=p.id, field=field,
                                 old_value_hash=hash_value(str(old) if old is not None else None, key)
                                 if field in HASHED_HISTORY_FIELDS else None,
                                 changed_by=caller.actor_id[:80]))
        setattr(p, field, new)
        changed.append(field)
    if changed:
        new_key = dedup_key(p.first_name, p.last_name, p.dob, p.phone, key)
        if new_key != p.dedup_key:
            other = (await s.execute(select(Patient.id).where(Patient.dedup_key == new_key,
                                                              Patient.id != p.id))).scalar_one_or_none()
            if other is not None:
                raise _duplicate(other)
            p.dedup_key = new_key
    await audit(s, caller, "update", "patient", p.id, patient_id=p.id, purpose=_purpose(request, caller),
                source_ip=_ip(request))
    await s.commit()
    log.info("patient.updated", extra={"patient_ref": patient_ref(p.id), "count": len(changed)})
    return patient_out(p) | {"changed_fields": changed}


@router.get("/patients/{patient_id}/contact-history")
async def contact_history(patient_id: uuid.UUID, request: Request,
                          caller: Caller = Depends(require_role("patient", "receptionist", "admin")),
                          s: AsyncSession = Depends(SessionDep)):
    await _check_scope(s, request, caller, patient_id, "read", "contact_history")
    await _get(s, patient_id)
    rows = (await s.execute(select(ContactHistory).where(ContactHistory.patient_id == patient_id)
                            .order_by(ContactHistory.changed_at))).scalars().all()
    await audit(s, caller, "read", "contact_history", patient_id, patient_id=patient_id,
                purpose=_purpose(request, caller), source_ip=_ip(request))
    await s.commit()
    return {"items": [{"field": r.field, "old_value_hash": r.old_value_hash, "changed_by": r.changed_by,
                       "changed_at": r.changed_at.isoformat()} for r in rows]}


@router.get("/patients/{patient_id}/consents")
async def get_consents(patient_id: uuid.UUID, request: Request,
                       caller: Caller = Depends(require_role("patient", "receptionist")),
                       s: AsyncSession = Depends(SessionDep)):
    await _check_scope(s, request, caller, patient_id, "read", "consent")
    await _get(s, patient_id)
    items = await _current_consents(s, patient_id)
    await audit(s, caller, "read", "consent", patient_id, patient_id=patient_id,
                purpose=_purpose(request, caller), source_ip=_ip(request))
    await s.commit()
    return {"patient_id": str(patient_id), "items": [consent_out(c) for c in items]}


@router.post("/patients/{patient_id}/consents", status_code=201)
async def record_consent(patient_id: uuid.UUID, body: ConsentIn, request: Request,
                         caller: Caller = Depends(require_role("patient", "receptionist")),
                         s: AsyncSession = Depends(SessionDep)):
    await _check_scope(s, request, caller, patient_id, "update", "consent")
    await _get(s, patient_id)
    s.add(Consent(patient_id=patient_id, type=body.type, granted=body.granted, recorded_by=caller.actor_id[:80]))
    await s.flush()
    await audit(s, caller, "update", "consent", patient_id, patient_id=patient_id,
                purpose=_purpose(request, caller), source_ip=_ip(request))
    items = await _current_consents(s, patient_id)
    await s.commit()
    return {"patient_id": str(patient_id), "items": [consent_out(c) for c in items]}


@router.get("/patients/{patient_id}/contact")
async def get_contact(patient_id: uuid.UUID, request: Request,
                      caller: Caller = Depends(require_role("system", "receptionist")),
                      s: AsyncSession = Depends(SessionDep)):
    p = await _get(s, patient_id)
    raw = caller.role == "system"
    await audit(s, caller, "read", "patient_contact", p.id, patient_id=p.id, purpose=_purpose(request, caller),
                source_ip=_ip(request))
    await s.commit()
    return {"patient_id": str(p.id), "preferred_channel": p.reminder_channel, "language": p.preferred_language,
            "phone": p.phone if raw else mask_phone(p.phone), "email": p.email if raw else mask_email(p.email),
            "masked": not raw}
