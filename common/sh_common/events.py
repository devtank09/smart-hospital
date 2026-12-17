"""Event contracts — the single source for event schemas (docs/04-events-spec.md §2–3).

`scripts/export_event_schemas.py` exports these to events/schemas/*.json. Producers validate `data`
against these models in `publish_event`; consumers validate in the consumer base.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str
    event_type: str
    event_version: int = 1
    occurred_at: datetime
    producer: str
    correlation_id: str
    traceparent: str | None = None
    patient_ref: str | None = None
    data: dict


# ---- patient-events
class PatientRegistered(_Data):
    patient_id: str
    mrn: str


# ---- appointment-events
class AppointmentBooked(_Data):
    appointment_id: str
    patient_id: str
    doctor_id: str
    department_code: str
    slot_start: datetime
    channel: Literal["agent", "portal", "reception"]


class AppointmentRescheduled(_Data):
    appointment_id: str
    patient_id: str
    doctor_id: str
    old_slot_start: datetime
    new_slot_start: datetime


class AppointmentCancelled(_Data):
    appointment_id: str
    patient_id: str
    doctor_id: str
    slot_start: datetime | None = None
    reason_code: str = "patient_request"


class PatientCheckedIn(_Data):
    appointment_id: str
    patient_id: str
    doctor_id: str | None = None
    department_code: str
    checked_in_at: datetime
    type: Literal["scheduled", "walk_in"]


class WaitlistSlotOffered(_Data):
    waitlist_id: str
    patient_id: str
    slot_start: datetime
    doctor_id: str
    offer_expires_at: datetime


class AppointmentNoShow(_Data):
    appointment_id: str
    department_code: str


# ---- emr-events
class LabOrdered(_Data):
    order_id: str
    encounter_id: str
    patient_id: str
    ordering_doctor_id: str
    tests: list[str] = Field(min_length=1)


class PrescriptionItem(_Data):
    drug_id: str
    dose: float
    unit: str
    frequency: str
    days: int
    route: str = "oral"


class PrescriptionIssued(_Data):
    prescription_id: str
    encounter_id: str
    patient_id: str
    prescriber_id: str
    items: list[PrescriptionItem] = Field(min_length=1)


class EncounterClosed(_Data):
    encounter_id: str
    patient_id: str
    doctor_id: str
    department_code: str
    services: list[str]


# ---- lab-events
class LabResultReady(_Data):
    order_id: str
    patient_id: str
    ordering_doctor_id: str
    result_ref: str
    abnormal: bool
    test_codes: list[str]


class CriticalLabValueDetected(_Data):
    alert_id: str
    order_id: str
    patient_id: str
    ordering_doctor_id: str
    test_code: str
    flag: Literal["critical_high", "critical_low"]
    value: float  # PHI: never log / never put on spans


# ---- pharmacy-events
class DispensedItem(_Data):
    drug_id: str
    qty: int


class MedicationDispensed(_Data):
    dispense_id: str
    prescription_id: str
    patient_id: str
    items: list[DispensedItem]


class StockBelowReorderLevel(_Data):
    drug_id: str
    category: str
    level: int
    reorder_level: int


# ---- bed-events
class PatientAdmitted(_Data):
    admission_id: str
    patient_id: str
    bed_id: str
    ward_code: str
    ward_type: str
    admitted_at: datetime


class PatientTransferred(_Data):
    admission_id: str
    patient_id: str
    from_bed_id: str
    to_bed_id: str
    ward_type: str


class PatientDischarged(_Data):
    admission_id: str
    patient_id: str
    bed_id: str
    discharged_at: datetime
    bed_days: int
    ward_type: str


class AdmissionCancelled(_Data):
    admission_id: str
    patient_id: str
    reason_code: str


# ---- billing-events
class InvoiceGenerated(_Data):
    invoice_id: str
    patient_id: str
    amount: float
    type: Literal["opd", "ipd"]


class PaymentReceived(_Data):
    invoice_id: str
    payment_id: str
    amount: float
    patient_id: str | None = None  # optional (v1-compatible): lets Notification address the receipt


EVENT_MODELS: dict[str, type[_Data]] = {
    m.__name__: m for m in (
        PatientRegistered, AppointmentBooked, AppointmentRescheduled, AppointmentCancelled, PatientCheckedIn,
        WaitlistSlotOffered, AppointmentNoShow, LabOrdered, PrescriptionIssued, EncounterClosed,
        LabResultReady, CriticalLabValueDetected, MedicationDispensed, StockBelowReorderLevel,
        PatientAdmitted, PatientTransferred, PatientDischarged, AdmissionCancelled, InvoiceGenerated,
        PaymentReceived,
    )
}

TOPIC_OF: dict[str, str] = {
    "PatientRegistered": "patient-events",
    **{e: "appointment-events" for e in ("AppointmentBooked", "AppointmentRescheduled", "AppointmentCancelled",
                                          "PatientCheckedIn", "WaitlistSlotOffered", "AppointmentNoShow")},
    **{e: "emr-events" for e in ("LabOrdered", "PrescriptionIssued", "EncounterClosed")},
    **{e: "lab-events" for e in ("LabResultReady", "CriticalLabValueDetected")},
    **{e: "pharmacy-events" for e in ("MedicationDispensed", "StockBelowReorderLevel")},
    **{e: "bed-events" for e in ("PatientAdmitted", "PatientTransferred", "PatientDischarged",
                                  "AdmissionCancelled")},
    **{e: "billing-events" for e in ("InvoiceGenerated", "PaymentReceived")},
}


def validate_data(event_type: str, data: dict) -> dict:
    model = EVENT_MODELS.get(event_type)
    if model is None:
        raise ValueError(f"Unknown event type {event_type}")
    return model.model_validate(data).model_dump(mode="json")
