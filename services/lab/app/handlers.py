"""Lab event handlers (docs/04): LabOrdered → work-queue order (idempotent on the EMR order id)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import LabOrder


async def on_lab_ordered(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    oid = uuid.UUID(d["order_id"])
    if await s.get(LabOrder, oid) is not None:
        return
    s.add(LabOrder(id=oid, patient_id=uuid.UUID(d["patient_id"]), encounter_id=uuid.UUID(d["encounter_id"]),
                   ordering_doctor_id=d["ordering_doctor_id"], tests=[t.upper() for t in d["tests"]],
                   status="ordered",
                   ordered_at=datetime.fromisoformat(ev["occurred_at"].replace("Z", "+00:00"))))


HANDLERS = {"LabOrdered": on_lab_ordered}
