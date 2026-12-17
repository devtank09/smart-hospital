"""Event handlers (docs/04 §8): accounts, charges, the discharge → invoice saga and its compensation.

Idempotency: the consumer base records processed_events; charges are additionally unique on
(source_event_id, tariff_code, source_ref).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app import service
from app.db_models import Account, Charge
from app.domain import bed_tariff_code, drug_tariff_code
from sh_common.telemetry import M

log = logging.getLogger(__name__)


def _ts(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


async def on_patient_registered(s: AsyncSession, ev: dict) -> None:
    await service.opd_account(s, uuid.UUID(ev["data"]["patient_id"]))


async def on_encounter_closed(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    acc = await service.target_account(s, uuid.UUID(d["patient_id"]))
    codes = d.get("services") or [f"CONSULT-{d['department_code'].upper()}"]
    for code in codes:
        await service.add_charge(s, acc, ev["event_id"], code.upper(), 1, source_ref=d["encounter_id"],
                                 occurred_at=_ts(ev["occurred_at"]))


async def on_lab_result_ready(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    acc = await service.target_account(s, uuid.UUID(d["patient_id"]))
    for code in d["test_codes"]:
        await service.add_charge(s, acc, ev["event_id"], f"LAB-{code.upper()}", 1, source_ref=d["order_id"],
                                 occurred_at=_ts(ev["occurred_at"]))


async def on_medication_dispensed(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    acc = await service.target_account(s, uuid.UUID(d["patient_id"]))
    for it in d["items"]:
        await service.add_charge(s, acc, ev["event_id"], drug_tariff_code(it["drug_id"]), it["qty"],
                                 source_ref=str(it["drug_id"]), occurred_at=_ts(ev["occurred_at"]))


async def on_patient_admitted(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    adm = uuid.UUID(d["admission_id"])
    if await service.ipd_account(s, adm) is None:
        s.add(Account(patient_id=uuid.UUID(d["patient_id"]), type="ipd", admission_id=adm,
                      ward_type=d["ward_type"].lower(), status="open"))
        await s.flush()


async def on_patient_transferred(s: AsyncSession, ev: dict) -> None:
    acc = await service.ipd_account(s, uuid.UUID(ev["data"]["admission_id"]))
    if acc is not None and acc.status == "open":
        acc.ward_type = ev["data"]["ward_type"].lower()


async def on_patient_discharged(s: AsyncSession, ev: dict) -> None:
    """Saga step: bed_days × BED-<ward_type>-DAY, close the IPD account, auto-generate the IPD invoice."""
    d = ev["data"]
    adm = uuid.UUID(d["admission_id"])
    acc = await service.ipd_account(s, adm)
    if acc is None:  # admitted event not seen (yet): open the account now
        acc = Account(patient_id=uuid.UUID(d["patient_id"]), type="ipd", admission_id=adm,
                      ward_type=d["ward_type"].lower(), status="open")
        s.add(acc)
        await s.flush()
    if acc.status != "open":
        log.info("billing.discharge_skipped", extra={"reason": acc.status, "resource_id": str(acc.id)})
        return
    acc.ward_type = d["ward_type"].lower()
    await service.add_charge(s, acc, ev["event_id"], bed_tariff_code(d["ward_type"]), max(1, int(d["bed_days"])),
                             source_ref=d["admission_id"], occurred_at=_ts(d["discharged_at"]))
    inv, _ = await service.create_invoice(s, acc)
    M.invoices_generated.add(1, {"type": inv.type})
    log.info("billing.invoice_generated", extra={"resource_id": str(inv.id), "kind": inv.type})


async def on_admission_cancelled(s: AsyncSession, ev: dict) -> None:
    """Compensation (docs/04 §8.2): void the IPD account and its charges; no invoice is generated."""
    d = ev["data"]
    adm = uuid.UUID(d["admission_id"])
    acc = await service.ipd_account(s, adm)
    if acc is None:  # cancellation seen first: record a void account so late events are ignored
        s.add(Account(patient_id=uuid.UUID(d["patient_id"]), type="ipd", admission_id=adm, status="void"))
        return
    if acc.status == "invoiced":
        log.warning("billing.cancel_after_invoice", extra={"resource_id": str(acc.id)})
        return
    acc.status = "void"
    await s.execute(update(Charge).where(Charge.account_id == acc.id, Charge.status == "open")
                    .values(status="void").execution_options(synchronize_session=False))


HANDLERS = {
    "PatientRegistered": on_patient_registered,
    "EncounterClosed": on_encounter_closed,
    "LabResultReady": on_lab_result_ready,
    "MedicationDispensed": on_medication_dispensed,
    "PatientAdmitted": on_patient_admitted,
    "PatientTransferred": on_patient_transferred,
    "PatientDischarged": on_patient_discharged,
    "AdmissionCancelled": on_admission_cancelled,
}
