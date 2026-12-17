"""Event handlers (docs/03 §10, docs/04 §6). Each notification has a unique idempotency key derived from
its source (appointment, admission, invoice or ``event_id``), so a repeated event never creates or sends twice.
Handlers only *schedule* rows; the sender loop performs the external side effect."""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Notification
from app.domain import reminder_schedule
from app.store import cancel_pending, enqueue
from sh_common.db import utcnow
from sh_common.privacy import patient_ref

log = logging.getLogger(__name__)


def _dt(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


async def _patient(s: AsyncSession, key: str, patient_id: str, template: str, payload: dict,
                   due_at: datetime | None = None, source_ref: str | None = None) -> bool:
    _, created = await enqueue(s, key=key, recipient_type="patient", recipient_id=patient_id,
                               template_code=template, payload=payload, due_at=due_at, source_ref=source_ref)
    if created:
        log.info("notification.scheduled", extra={"kind": template, "patient_ref": patient_ref(patient_id)})
    return created


async def _staff(s: AsyncSession, key: str, recipient_id: str, template: str, payload: dict,
                 source_ref: str | None = None) -> bool:
    _, created = await enqueue(s, key=key, recipient_type="staff", recipient_id=recipient_id,
                               template_code=template, payload=payload, channel="in_app", source_ref=source_ref)
    if created:
        log.info("notification.scheduled", extra={"kind": template})
    return created


async def _schedule_appointment(s: AsyncSession, d: dict, slot: str, key_suffix: str, confirm_template: str,
                                confirm_key: str) -> None:
    aid, pid = d["appointment_id"], d["patient_id"]
    payload = {"appointment_id": aid, "slot_start": slot, "doctor_id": d["doctor_id"]}
    await _patient(s, f"appt:{aid}:{confirm_key}{key_suffix}", pid, confirm_template, payload, source_ref=aid)
    for name, due in reminder_schedule(_dt(slot), utcnow()):
        await _patient(s, f"appt:{aid}:{name}{key_suffix}", pid, f"appt_{name}", payload, due_at=due,
                       source_ref=aid)


async def on_booked(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    cancelled = (await s.execute(select(Notification.id).where(
        Notification.idempotency_key == f"appt:{d['appointment_id']}:cancelled"))).first()
    if cancelled:  # out-of-order delivery: the cancellation already arrived
        return
    await _schedule_appointment(s, d, d["slot_start"], "", "appt_confirmed", "confirmed")


async def on_rescheduled(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await cancel_pending(s, d["appointment_id"], f"appt:{d['appointment_id']}:reminder")
    await _schedule_appointment(s, d, d["new_slot_start"], f":{ev['event_id']}", "appt_rescheduled",
                                "rescheduled")


async def on_cancelled(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    aid = d["appointment_id"]
    await cancel_pending(s, aid, f"appt:{aid}:")
    await _patient(s, f"appt:{aid}:cancelled", d["patient_id"], "appt_cancelled",
                   {"appointment_id": aid, "reason_code": d.get("reason_code")}, source_ref=aid)


async def on_waitlist_offer(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _patient(s, f"waitlist:{ev['event_id']}", d["patient_id"], "waitlist_offer",
                   {"waitlist_id": d["waitlist_id"], "slot_start": d["slot_start"], "doctor_id": d["doctor_id"],
                    "offer_expires_at": d["offer_expires_at"]}, source_ref=d["waitlist_id"])


async def on_lab_result_ready(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _staff(s, f"result:{d['order_id']}:{d['result_ref']}", d["ordering_doctor_id"], "result_ready",
                 {"order_id": d["order_id"], "result_ref": d["result_ref"], "abnormal": d["abnormal"]},
                 source_ref=d["order_id"])


async def on_critical_lab(s: AsyncSession, ev: dict) -> None:
    """ADR-014: deterministic doctor alert, same key the Lab Results Agent's notify_doctor uses.
    The critical ``value`` is PHI and is deliberately not copied into the payload or logs."""
    d = ev["data"]
    created = await _staff(s, f"critical:{ev['event_id']}", d["ordering_doctor_id"], "critical_lab_doctor",
                           {"alert_id": d["alert_id"], "order_id": d["order_id"], "test_code": d["test_code"],
                            "flag": d["flag"]}, source_ref=d["alert_id"])
    if created:
        log.info("notification.critical_scheduled", extra={"resource_type": "lab_alert", "resource_id": d["alert_id"]})


async def on_stock_low(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _staff(s, f"stock:{ev['event_id']}", "role:pharmacist", "stock_low",
                 {"drug_id": d["drug_id"], "category": d["category"], "level": d["level"],
                  "reorder_level": d["reorder_level"]}, source_ref=d["drug_id"])


async def on_admitted(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _patient(s, f"adm:{d['admission_id']}:admitted", d["patient_id"], "admission_notice",
                   {"admission_id": d["admission_id"], "ward_code": d["ward_code"], "admitted_at": d["admitted_at"]},
                   source_ref=d["admission_id"])


async def on_discharged(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _patient(s, f"adm:{d['admission_id']}:discharge_instructions", d["patient_id"],
                   "discharge_instructions",
                   {"admission_id": d["admission_id"], "discharged_at": d["discharged_at"]},
                   source_ref=d["admission_id"])


async def on_invoice(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _patient(s, f"inv:{d['invoice_id']}:ready", d["patient_id"], "invoice_ready",
                   {"invoice_id": d["invoice_id"], "amount": d["amount"], "type": d["type"]},
                   source_ref=d["invoice_id"])


async def on_payment(s: AsyncSession, ev: dict) -> None:
    """PaymentReceived carries no patient_id; the recipient comes from the invoice_ready notification."""
    d = ev["data"]
    inv = (await s.execute(select(Notification).where(
        Notification.idempotency_key == f"inv:{d['invoice_id']}:ready"))).scalar_one_or_none()
    if inv is None:
        log.warning("notification.recipient_unknown", extra={"kind": "payment_received", "resource_type": "invoice",
                                                             "resource_id": d["invoice_id"]})
        return
    await _patient(s, f"pay:{d['payment_id']}:receipt", inv.recipient_id, "payment_received",
                   {"invoice_id": d["invoice_id"], "payment_id": d["payment_id"], "amount": d["amount"]},
                   source_ref=d["invoice_id"])


HANDLERS = {
    "AppointmentBooked": on_booked, "AppointmentRescheduled": on_rescheduled,
    "AppointmentCancelled": on_cancelled, "WaitlistSlotOffered": on_waitlist_offer,
    "LabResultReady": on_lab_result_ready, "CriticalLabValueDetected": on_critical_lab,
    "StockBelowReorderLevel": on_stock_low, "PatientAdmitted": on_admitted, "PatientDischarged": on_discharged,
    "InvoiceGenerated": on_invoice, "PaymentReceived": on_payment,
}
