"""Event handlers: PrescriptionIssued → verification queue (status pending_check)."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import QueueItem

log = logging.getLogger(__name__)


async def on_prescription_issued(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    pid = uuid.UUID(d["prescription_id"])
    if await s.get(QueueItem, pid) is not None:  # same prescription re-published under a new event id
        log.info("pharmacy.queue_duplicate", extra={"event_id": ev["event_id"]})
        return
    s.add(QueueItem(prescription_id=pid, patient_id=uuid.UUID(d["patient_id"]),
                    encounter_id=uuid.UUID(d["encounter_id"]), prescriber_id=d["prescriber_id"],
                    items=d["items"], status="pending_check"))
    log.info("pharmacy.queued", extra={"event_id": ev["event_id"], "patient_ref": ev.get("patient_ref")})


HANDLERS = {"PrescriptionIssued": on_prescription_issued}
