"""Event handlers: keep slot display_status in sync with bookings (ADR-019; display only)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Slot


async def _set(s: AsyncSession, doctor_id: str, start: str | None, status: str) -> None:
    if not start:
        return
    when = datetime.fromisoformat(start.replace("Z", "+00:00"))
    slot = (await s.execute(select(Slot).where(Slot.doctor_id == uuid.UUID(doctor_id), Slot.start == when))
            ).scalar_one_or_none()
    if slot:
        slot.display_status = status


async def on_booked(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _set(s, d["doctor_id"], d["slot_start"], "booked")


async def on_rescheduled(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _set(s, d["doctor_id"], d["old_slot_start"], "free")
    await _set(s, d["doctor_id"], d["new_slot_start"], "booked")


async def on_cancelled(s: AsyncSession, ev: dict) -> None:
    d = ev["data"]
    await _set(s, d["doctor_id"], d.get("slot_start"), "free")


HANDLERS = {"AppointmentBooked": on_booked, "AppointmentRescheduled": on_rescheduled,
            "AppointmentCancelled": on_cancelled}
