"""EMR event handlers (docs/04). Idempotency is provided by processed_events; handlers are also
naturally idempotent (lookups by appointment/admission/order id before creating)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Chart, Encounter, LabOrder, Prescription
from app.domain import encounter_type_for_checkin
from sh_common.db import utcnow


def _dt(v: str | None) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else utcnow()


async def _ensure_chart(s: AsyncSession, patient_id: uuid.UUID, mrn: str | None = None) -> None:
    chart = await s.get(Chart, patient_id)
    if chart is None:
        s.add(Chart(patient_id=patient_id, mrn=mrn))
    elif mrn and not chart.mrn:
        chart.mrn = mrn


async def on_patient_registered(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _ensure_chart(s, uuid.UUID(d["patient_id"]), d.get("mrn"))


async def on_checked_in(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    appt = uuid.UUID(d["appointment_id"])
    if (await s.execute(select(Encounter).where(Encounter.appointment_id == appt))).first():
        return
    pid = uuid.UUID(d["patient_id"])
    await _ensure_chart(s, pid)
    s.add(Encounter(patient_id=pid, appointment_id=appt, type=encounter_type_for_checkin(d["type"]),
                    status="open", doctor_id=d.get("doctor_id"), department_code=d["department_code"],
                    opened_at=_dt(d.get("checked_in_at"))))


async def on_lab_result_ready(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    order = await s.get(LabOrder, uuid.UUID(d["order_id"]))
    if order:
        order.result_ref, order.status = d["result_ref"], "resulted"


async def on_dispensed(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    rx = await s.get(Prescription, uuid.UUID(d["prescription_id"]))
    if rx and rx.status != "cancelled":
        rx.status = "dispensed"


async def _admission(s: AsyncSession, admission_id: str) -> Encounter | None:
    return (await s.execute(select(Encounter).where(Encounter.admission_id == uuid.UUID(admission_id)))
            ).scalar_one_or_none()


async def on_admitted(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    if await _admission(s, d["admission_id"]) is not None:
        return
    pid = uuid.UUID(d["patient_id"])
    await _ensure_chart(s, pid)
    s.add(Encounter(patient_id=pid, admission_id=uuid.UUID(d["admission_id"]), type="ipd", status="open",
                    opened_at=_dt(d.get("admitted_at"))))


async def on_discharged(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    enc = await _admission(s, d["admission_id"])
    if enc and enc.status == "open":
        enc.status, enc.closed_at = "closed", _dt(d.get("discharged_at"))


async def on_admission_cancelled(s: AsyncSession, ev: dict) -> None:
    enc = await _admission(s, ev["data"]["admission_id"])
    if enc:
        enc.status, enc.closed_at = "entered_in_error", enc.closed_at or utcnow()


HANDLERS = {
    "PatientRegistered": on_patient_registered,
    "PatientCheckedIn": on_checked_in,
    "LabResultReady": on_lab_result_ready,
    "MedicationDispensed": on_dispensed,
    "PatientAdmitted": on_admitted,
    "PatientDischarged": on_discharged,
    "AdmissionCancelled": on_admission_cancelled,
}
