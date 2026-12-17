"""EMR REST API v1 (docs/03 §5). Every read/write of clinical data is audited (docs/06 §4)."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import (
    Allergy,
    Chart,
    Diagnosis,
    Encounter,
    LabOrder,
    Note,
    NoteVersion,
    Prescription,
    PrescriptionItem,
    Summary,
    TriageNote,
    Vital,
)
from app.domain import consultation_services, next_version
from sh_common.app import SessionDep
from sh_common.audit import audit
from sh_common.auth import Caller, require_role
from sh_common.db import utcnow
from sh_common.errors import Conflict, NotFound, ValidationFailed
from sh_common.outbox import publish_event
from sh_common.telemetry import M

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["emr"])

CLINICAL = require_role("doctor", "nurse", "system")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EncounterIn(_In):
    patient_id: uuid.UUID
    type: Literal["opd", "walk_in", "ipd"] = "walk_in"
    doctor_id: str | None = None
    department_code: str | None = Field(default=None, max_length=10)


class AllergyIn(_In):
    substance: str = Field(min_length=1, max_length=80)
    substance_class: str | None = Field(default=None, max_length=80)
    reaction: str | None = Field(default=None, max_length=120)
    severity: Literal["mild", "moderate", "severe", "life_threatening"] = "moderate"


class VitalsIn(_In):
    bp_sys: int | None = Field(default=None, ge=30, le=300)
    bp_dia: int | None = Field(default=None, ge=10, le=200)
    pulse: int | None = Field(default=None, ge=10, le=300)
    temp_c: float | None = Field(default=None, ge=25, le=45)
    spo2: int | None = Field(default=None, ge=30, le=100)
    resp_rate: int | None = Field(default=None, ge=1, le=80)
    weight_kg: float | None = Field(default=None, gt=0, le=500)


class NoteIn(_In):
    kind: Literal["complaint", "findings", "diagnosis", "plan"]
    text: str = Field(min_length=1, max_length=10000)


class NoteAmendIn(_In):
    text: str = Field(min_length=1, max_length=10000)
    amend_reason: str = Field(min_length=3, max_length=200)


class DiagnosisIn(_In):
    code: str = Field(min_length=1, max_length=20)
    description: str = Field(min_length=1, max_length=200)


class OrderIn(_In):
    tests: list[str] = Field(min_length=1, max_length=30)


class RxItemIn(_In):
    drug_id: str = Field(min_length=1, max_length=80)
    dose: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=20)
    frequency: str = Field(min_length=1, max_length=40)
    days: int = Field(ge=1, le=365)
    route: str = Field(default="oral", min_length=1, max_length=20)


class PrescriptionIn(_In):
    encounter_id: uuid.UUID
    items: list[RxItemIn] = Field(min_length=1, max_length=20)


class TriageIn(_In):
    urgency: Literal["emergency", "urgent", "standard", "non_urgent"]
    department_code: str | None = Field(default=None, max_length=10)
    reasons: list = Field(default_factory=list)
    red_flags: list = Field(default_factory=list)


class Statement(BaseModel):
    text: str = Field(min_length=1)
    source_ref: str | None = None


class SummaryIn(_In):
    kind: Literal["encounter", "discharge"] = "encounter"
    statements: list[Statement] = Field(min_length=1)


class ApproveIn(_In):
    content: dict | list | None = None


class RejectIn(_In):
    reason: str = Field(min_length=3, max_length=200)


# ---------------------------------------------------------------- helpers
def actor(c: Caller) -> str:
    return c.staff_id or c.sub


def _iso(v):
    return v.isoformat() if v else None


def allergy_out(a: Allergy) -> dict:
    return {"id": str(a.id), "patient_id": str(a.patient_id), "substance": a.substance,
            "substance_class": a.substance_class, "reaction": a.reaction, "severity": a.severity,
            "recorded_by": a.recorded_by, "created_at": _iso(a.created_at)}


def vital_out(v: Vital) -> dict:
    return {"id": str(v.id), "encounter_id": str(v.encounter_id), "bp_sys": v.bp_sys, "bp_dia": v.bp_dia,
            "pulse": v.pulse, "temp_c": v.temp_c, "spo2": v.spo2, "resp_rate": v.resp_rate,
            "weight_kg": v.weight_kg, "recorded_by": v.recorded_by, "recorded_at": _iso(v.recorded_at)}


def encounter_head(e: Encounter) -> dict:
    return {"id": str(e.id), "patient_id": str(e.patient_id), "type": e.type, "status": e.status,
            "doctor_id": e.doctor_id, "department_code": e.department_code,
            "appointment_id": str(e.appointment_id) if e.appointment_id else None,
            "admission_id": str(e.admission_id) if e.admission_id else None,
            "opened_at": _iso(e.opened_at), "closed_at": _iso(e.closed_at)}


def diagnosis_out(d: Diagnosis) -> dict:
    return {"id": str(d.id), "encounter_id": str(d.encounter_id), "code": d.code, "description": d.description}


def order_out(o: LabOrder) -> dict:
    return {"id": str(o.id), "encounter_id": str(o.encounter_id), "patient_id": str(o.patient_id),
            "tests": list(o.tests), "ordered_by": o.ordered_by, "status": o.status, "result_ref": o.result_ref,
            "created_at": _iso(o.created_at)}


def item_out(i: PrescriptionItem) -> dict:
    return {"id": str(i.id), "drug_id": i.drug_id, "dose": i.dose, "unit": i.unit, "frequency": i.frequency,
            "days": i.days, "route": i.route}


def rx_out(p: Prescription, items: list[PrescriptionItem]) -> dict:
    return {"id": str(p.id), "encounter_id": str(p.encounter_id), "patient_id": str(p.patient_id),
            "prescriber_id": p.prescriber_id, "status": p.status, "created_at": _iso(p.created_at),
            "items": [item_out(i) for i in items]}


def triage_out(t: TriageNote) -> dict:
    return {"id": str(t.id), "encounter_id": str(t.encounter_id), "urgency": t.urgency,
            "department_code": t.department_code, "reasons": t.reasons, "red_flags": t.red_flags,
            "ai_generated": t.ai_generated, "created_by": t.created_by, "created_at": _iso(t.created_at)}


def summary_out(m: Summary) -> dict:
    return {"id": str(m.id), "encounter_id": str(m.encounter_id), "kind": m.kind, "status": m.status,
            "content": m.content, "ai_generated": m.ai_generated, "approved_by": m.approved_by,
            "approved_at": _iso(m.approved_at), "reject_reason": m.reject_reason,
            "created_at": _iso(m.created_at)}


async def _encounter(s: AsyncSession, encounter_id: uuid.UUID) -> Encounter:
    e = await s.get(Encounter, encounter_id)
    if e is None:
        raise NotFound("Encounter not found")
    return e


async def _open_encounter(s: AsyncSession, encounter_id: uuid.UUID) -> Encounter:
    e = await _encounter(s, encounter_id)
    if e.status != "open":
        raise Conflict(f"Encounter is {e.status}")
    return e


async def _allergies(s: AsyncSession, patient_id) -> list[dict]:
    rows = (await s.execute(select(Allergy).where(Allergy.patient_id == patient_id)
                            .order_by(Allergy.created_at))).scalars()
    return [allergy_out(a) for a in rows]


async def _rx_items(s: AsyncSession, rx_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[PrescriptionItem]]:
    out: dict[uuid.UUID, list[PrescriptionItem]] = {i: [] for i in rx_ids}
    if rx_ids:
        for it in (await s.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id.in_(rx_ids))
                                   .order_by(PrescriptionItem.created_at))).scalars():
            out[it.prescription_id].append(it)
    return out


async def _notes(s: AsyncSession, encounter_id: uuid.UUID) -> list[dict]:
    notes = (await s.execute(select(Note).where(Note.encounter_id == encounter_id)
                             .order_by(Note.created_at))).scalars().all()
    if not notes:
        return []
    versions: dict[uuid.UUID, list[NoteVersion]] = {n.id: [] for n in notes}
    for v in (await s.execute(select(NoteVersion).where(NoteVersion.note_id.in_(list(versions)))
                              .order_by(NoteVersion.version))).scalars():
        versions[v.note_id].append(v)
    out = []
    for n in notes:
        vs = versions[n.id]
        cur = next((v for v in vs if v.version == n.current_version), vs[-1] if vs else None)
        out.append({"id": str(n.id), "encounter_id": str(n.encounter_id), "kind": n.kind,
                    "current_version": n.current_version, "author_id": n.author_id,
                    "text": cur.text if cur else None,
                    "versions": [{"version": v.version, "text": v.text, "author_id": v.author_id,
                                  "created_at": _iso(v.created_at), "amend_reason": v.amend_reason}
                                 for v in vs]})
    return out


async def _all(s: AsyncSession, model, encounter_id: uuid.UUID, order_col=None) -> list:
    q = select(model).where(model.encounter_id == encounter_id).order_by(order_col or model.created_at)
    return list((await s.execute(q)).scalars())


# ---------------------------------------------------------------- encounters
@router.post("/encounters", status_code=201)
async def open_encounter(body: EncounterIn, caller: Caller = Depends(require_role("doctor", "nurse")),
                         s: AsyncSession = Depends(SessionDep)):
    if await s.get(Chart, body.patient_id) is None:
        s.add(Chart(patient_id=body.patient_id))
    e = Encounter(patient_id=body.patient_id, type=body.type, status="open",
                  doctor_id=body.doctor_id or (actor(caller) if caller.role == "doctor" else None),
                  department_code=body.department_code.upper() if body.department_code else None)
    s.add(e)
    await s.flush()
    await audit(s, caller, "create", "encounter", e.id, patient_id=e.patient_id)
    await s.commit()
    return encounter_head(e)


@router.get("/encounters/{encounter_id}")
async def get_encounter(encounter_id: uuid.UUID,
                        caller: Caller = Depends(require_role("doctor", "nurse", "patient", "system")),
                        s: AsyncSession = Depends(SessionDep)):
    e = await _encounter(s, encounter_id)
    caller.assert_patient_scope(e.patient_id)
    if caller.role == "patient":  # summary-only view (docs/06 §2: EMR R summary (O))
        summaries = [summary_out(m) for m in await _all(s, Summary, e.id) if m.status == "approved"]
        out = {**encounter_head(e), "view": "summary",
               "diagnoses": [diagnosis_out(d) for d in await _all(s, Diagnosis, e.id)],
               "summaries": summaries}
        await audit(s, caller, "read", "encounter_summary", e.id, patient_id=e.patient_id)
        await s.commit()
        return out
    rxs = await _all(s, Prescription, e.id)
    items = await _rx_items(s, [p.id for p in rxs])
    out = {
        **encounter_head(e),
        "allergies": await _allergies(s, e.patient_id),  # always first / prominent
        "vitals": [vital_out(v) for v in await _all(s, Vital, e.id, Vital.recorded_at)],
        "notes": await _notes(s, e.id),
        "diagnoses": [diagnosis_out(d) for d in await _all(s, Diagnosis, e.id)],
        "lab_orders": [order_out(o) for o in await _all(s, LabOrder, e.id)],
        "prescriptions": [rx_out(p, items[p.id]) for p in rxs],
        "triage_notes": [triage_out(t) for t in await _all(s, TriageNote, e.id)],
        "summaries": [summary_out(m) for m in await _all(s, Summary, e.id)],
    }
    await audit(s, caller, "read", "encounter", e.id, patient_id=e.patient_id)
    await s.commit()
    return out


@router.post("/encounters/{encounter_id}/close")
async def close_encounter(encounter_id: uuid.UUID, caller: Caller = Depends(require_role("doctor")),
                          s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, encounter_id)
    e.status, e.closed_at = "closed", utcnow()
    if not e.doctor_id:
        e.doctor_id = actor(caller)
    dept = (e.department_code or "GEN").upper()
    await publish_event(s, "EncounterClosed", {
        "encounter_id": str(e.id), "patient_id": str(e.patient_id), "doctor_id": e.doctor_id,
        "department_code": dept, "services": consultation_services(dept)}, patient_id=e.patient_id)
    await audit(s, caller, "update", "encounter", e.id, patient_id=e.patient_id)
    await s.commit()
    log.info("encounter.closed", extra={"resource_type": "encounter", "resource_id": str(e.id)})
    return encounter_head(e)


@router.get("/patients/{patient_id}/encounters")
async def patient_encounters(patient_id: uuid.UUID,
                             caller: Caller = Depends(require_role("doctor", "nurse", "patient", "system")),
                             s: AsyncSession = Depends(SessionDep)):
    caller.assert_patient_scope(patient_id)
    rows = (await s.execute(select(Encounter).where(Encounter.patient_id == patient_id)
                            .order_by(Encounter.opened_at.desc()))).scalars()
    items = [encounter_head(e) for e in rows]
    await audit(s, caller, "read", "encounter_list", patient_id, patient_id=patient_id)
    await s.commit()
    return {"items": items}


# ---------------------------------------------------------------- allergies
@router.get("/patients/{patient_id}/allergies")
async def list_allergies(patient_id: uuid.UUID,
                         caller: Caller = Depends(require_role("doctor", "nurse", "pharmacist", "system")),
                         s: AsyncSession = Depends(SessionDep)):
    items = await _allergies(s, patient_id)
    await audit(s, caller, "read", "allergy", patient_id, patient_id=patient_id)
    await s.commit()
    return {"items": items}


@router.post("/patients/{patient_id}/allergies", status_code=201)
async def add_allergy(patient_id: uuid.UUID, body: AllergyIn, caller: Caller = Depends(require_role("doctor", "nurse")),
                      s: AsyncSession = Depends(SessionDep)):
    if await s.get(Chart, patient_id) is None:
        s.add(Chart(patient_id=patient_id))
    a = Allergy(patient_id=patient_id, substance=body.substance, substance_class=body.substance_class,
                reaction=body.reaction, severity=body.severity, recorded_by=actor(caller))
    s.add(a)
    await s.flush()
    await audit(s, caller, "create", "allergy", a.id, patient_id=patient_id)
    await s.commit()
    return allergy_out(a)


# ---------------------------------------------------------------- vitals
@router.get("/patients/{patient_id}/vitals")
async def patient_vitals(patient_id: uuid.UUID, caller: Caller = Depends(CLINICAL),
                         s: AsyncSession = Depends(SessionDep)):
    rows = (await s.execute(select(Vital).join(Encounter, Vital.encounter_id == Encounter.id)
                            .where(Encounter.patient_id == patient_id).order_by(Vital.recorded_at.desc())
                            .limit(200))).scalars()
    items = [vital_out(v) for v in rows]
    await audit(s, caller, "read", "vitals", patient_id, patient_id=patient_id)
    await s.commit()
    return {"items": items}


@router.get("/encounters/{encounter_id}/vitals")
async def encounter_vitals(encounter_id: uuid.UUID, caller: Caller = Depends(CLINICAL),
                           s: AsyncSession = Depends(SessionDep)):
    e = await _encounter(s, encounter_id)
    items = [vital_out(v) for v in await _all(s, Vital, e.id, Vital.recorded_at)]
    await audit(s, caller, "read", "vitals", e.id, patient_id=e.patient_id)
    await s.commit()
    return {"items": items}


@router.post("/encounters/{encounter_id}/vitals", status_code=201)
async def record_vitals(encounter_id: uuid.UUID, body: VitalsIn,
                        caller: Caller = Depends(require_role("nurse", "doctor")),
                        s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, encounter_id)
    if not body.model_dump(exclude_none=True):
        raise ValidationFailed("At least one vital sign is required")
    v = Vital(encounter_id=e.id, recorded_by=actor(caller), **body.model_dump())
    s.add(v)
    await s.flush()
    await audit(s, caller, "create", "vitals", v.id, patient_id=e.patient_id)
    await s.commit()
    return vital_out(v)


# ---------------------------------------------------------------- notes (EMR-1 amendment history)
@router.post("/encounters/{encounter_id}/notes", status_code=201)
async def add_note(encounter_id: uuid.UUID, body: NoteIn, caller: Caller = Depends(require_role("doctor")),
                   s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, encounter_id)
    n = Note(encounter_id=e.id, kind=body.kind, current_version=1, author_id=actor(caller))
    s.add(n)
    await s.flush()
    s.add(NoteVersion(note_id=n.id, version=1, text=body.text, author_id=actor(caller)))
    await audit(s, caller, "create", "note", n.id, patient_id=e.patient_id)
    await s.commit()
    return next(x for x in await _notes(s, e.id) if x["id"] == str(n.id))


@router.put("/notes/{note_id}")
async def amend_note(note_id: uuid.UUID, body: NoteAmendIn, caller: Caller = Depends(require_role("doctor")),
                     s: AsyncSession = Depends(SessionDep)):
    n = (await s.execute(select(Note).where(Note.id == note_id).with_for_update())).scalar_one_or_none()
    if n is None:
        raise NotFound("Note not found")
    e = await _encounter(s, n.encounter_id)
    if e.status == "entered_in_error":
        raise Conflict("Encounter was entered in error")
    n.current_version = next_version(n.current_version)
    s.add(NoteVersion(note_id=n.id, version=n.current_version, text=body.text, author_id=actor(caller),
                      amend_reason=body.amend_reason))
    await audit(s, caller, "update", "note", n.id, patient_id=e.patient_id)
    await s.commit()
    return next(x for x in await _notes(s, e.id) if x["id"] == str(n.id))


# ---------------------------------------------------------------- diagnoses
@router.post("/encounters/{encounter_id}/diagnoses", status_code=201)
async def add_diagnosis(encounter_id: uuid.UUID, body: DiagnosisIn, caller: Caller = Depends(require_role("doctor")),
                        s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, encounter_id)
    d = Diagnosis(encounter_id=e.id, code=body.code.upper(), description=body.description)
    s.add(d)
    await s.flush()
    await audit(s, caller, "create", "diagnosis", d.id, patient_id=e.patient_id)
    await s.commit()
    return diagnosis_out(d)


# ---------------------------------------------------------------- lab orders
@router.post("/encounters/{encounter_id}/orders", status_code=201)
async def order_tests(encounter_id: uuid.UUID, body: OrderIn, caller: Caller = Depends(require_role("doctor")),
                      s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, encounter_id)
    tests = list(dict.fromkeys(t.strip().upper() for t in body.tests if t.strip()))
    if not tests:
        raise ValidationFailed("At least one test code is required")
    o = LabOrder(id=uuid.uuid4(), encounter_id=e.id, patient_id=e.patient_id, tests=tests, ordered_by=actor(caller))
    s.add(o)
    await publish_event(s, "LabOrdered", {"order_id": str(o.id), "encounter_id": str(e.id),
                                          "patient_id": str(e.patient_id), "ordering_doctor_id": actor(caller),
                                          "tests": tests}, patient_id=e.patient_id)
    await audit(s, caller, "create", "lab_order", o.id, patient_id=e.patient_id)
    await s.commit()
    return order_out(o)


@router.get("/encounters/{encounter_id}/orders")
async def list_orders(encounter_id: uuid.UUID, caller: Caller = Depends(CLINICAL),
                      s: AsyncSession = Depends(SessionDep)):
    e = await _encounter(s, encounter_id)
    items = [order_out(o) for o in await _all(s, LabOrder, e.id)]
    await audit(s, caller, "read", "lab_order", e.id, patient_id=e.patient_id)
    await s.commit()
    return {"items": items}


# ---------------------------------------------------------------- prescriptions
@router.post("/prescriptions", status_code=201)
async def prescribe(body: PrescriptionIn, caller: Caller = Depends(require_role("doctor")),
                    s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, body.encounter_id)
    p = Prescription(id=uuid.uuid4(), encounter_id=e.id, patient_id=e.patient_id, prescriber_id=actor(caller),
                     status="issued")
    s.add(p)
    await s.flush()
    items = [PrescriptionItem(prescription_id=p.id, **i.model_dump()) for i in body.items]
    s.add_all(items)
    await publish_event(s, "PrescriptionIssued", {
        "prescription_id": str(p.id), "encounter_id": str(e.id), "patient_id": str(e.patient_id),
        "prescriber_id": p.prescriber_id, "items": [i.model_dump() for i in body.items]}, patient_id=e.patient_id)
    await audit(s, caller, "create", "prescription", p.id, patient_id=e.patient_id)
    await s.commit()
    M.prescriptions_issued.add(1)
    log.info("prescription.issued", extra={"resource_type": "prescription", "resource_id": str(p.id),
                                           "count": len(items)})
    return rx_out(p, items)


@router.get("/prescriptions/{prescription_id}")
async def get_prescription(prescription_id: uuid.UUID,
                           caller: Caller = Depends(require_role("doctor", "pharmacist", "nurse", "system")),
                           s: AsyncSession = Depends(SessionDep)):
    p = await s.get(Prescription, prescription_id)
    if p is None:
        raise NotFound("Prescription not found")
    items = (await _rx_items(s, [p.id]))[p.id]
    await audit(s, caller, "read", "prescription", p.id, patient_id=p.patient_id)
    await s.commit()
    return rx_out(p, items)


# ---------------------------------------------------------------- triage notes
@router.post("/encounters/{encounter_id}/triage-notes", status_code=201)
async def add_triage_note(encounter_id: uuid.UUID, body: TriageIn,
                          caller: Caller = Depends(require_role("nurse", "system")),
                          s: AsyncSession = Depends(SessionDep)):
    e = await _open_encounter(s, encounter_id)
    t = TriageNote(encounter_id=e.id, urgency=body.urgency,
                   department_code=body.department_code.upper() if body.department_code else None,
                   reasons=body.reasons, red_flags=body.red_flags, ai_generated=caller.role == "system",
                   created_by=caller.agent if caller.role == "system" and caller.agent else actor(caller))
    s.add(t)
    await s.flush()
    await audit(s, caller, "create", "triage_note", t.id, patient_id=e.patient_id)
    await s.commit()
    return triage_out(t)


# ---------------------------------------------------------------- summaries (AI draft → doctor approval)
@router.post("/encounters/{encounter_id}/summaries", status_code=201)
async def save_summary_draft(encounter_id: uuid.UUID, body: SummaryIn,
                             caller: Caller = Depends(require_role("system")),
                             s: AsyncSession = Depends(SessionDep)):
    e = await _encounter(s, encounter_id)
    if e.status == "entered_in_error":
        raise Conflict("Encounter was entered in error")
    m = Summary(encounter_id=e.id, kind=body.kind, status="draft", ai_generated=True,
                content={"statements": [st.model_dump() for st in body.statements]},
                created_by=caller.agent or caller.sub)
    s.add(m)
    await s.flush()
    await audit(s, caller, "create", "summary", m.id, patient_id=e.patient_id)
    await s.commit()
    return summary_out(m)


async def _draft(s: AsyncSession, summary_id: uuid.UUID) -> tuple[Summary, Encounter]:
    m = (await s.execute(select(Summary).where(Summary.id == summary_id).with_for_update())).scalar_one_or_none()
    if m is None:
        raise NotFound("Summary not found")
    if m.status != "draft":
        raise Conflict(f"Summary is already {m.status}")
    return m, await _encounter(s, m.encounter_id)


@router.post("/summaries/{summary_id}/approve")
async def approve_summary(summary_id: uuid.UUID, body: ApproveIn, caller: Caller = Depends(require_role("doctor")),
                          s: AsyncSession = Depends(SessionDep)):
    m, e = await _draft(s, summary_id)
    if body.content is not None:
        m.content = body.content if isinstance(body.content, dict) else {"statements": body.content}
    m.status, m.approved_by, m.approved_at = "approved", actor(caller), utcnow()
    await audit(s, caller, "approve", "summary", m.id, patient_id=e.patient_id)
    await s.commit()
    return summary_out(m)


@router.post("/summaries/{summary_id}/reject")
async def reject_summary(summary_id: uuid.UUID, body: RejectIn, caller: Caller = Depends(require_role("doctor")),
                         s: AsyncSession = Depends(SessionDep)):
    m, e = await _draft(s, summary_id)
    m.status, m.reject_reason = "rejected", body.reason
    await audit(s, caller, "update", "summary", m.id, patient_id=e.patient_id)
    await s.commit()
    return summary_out(m)

