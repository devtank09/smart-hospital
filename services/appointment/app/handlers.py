"""Background work (ADR-023). The service consumes no events; this loop expires waiting-list offers
(re-offering the slot to the next matching entry) and purges idempotency keys older than 24 h."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import delete, select

from app.api import IDEMPOTENCY_TTL, offer_slot
from app.db_models import Appointment, IdempotencyKey, WaitingList
from sh_common.app import ServiceContext
from sh_common.db import utcnow

log = logging.getLogger(__name__)


async def expire_offers_once(ctx: ServiceContext) -> int:
    """Expire overdue offers (SKIP LOCKED, safe with replicas) and pass each slot to the next in line."""
    n = 0
    async with ctx.db.sessionmaker() as s:
        rows = (await s.execute(
            select(WaitingList).where(WaitingList.status == "offered", WaitingList.offer_expires_at < utcnow())
            .order_by(WaitingList.offer_expires_at).limit(50).with_for_update(skip_locked=True))).scalars().all()
        for w in rows:
            w.status = "expired"
            taken = (await s.execute(select(Appointment.id).where(
                Appointment.doctor_id == w.offered_doctor_id, Appointment.slot_start == w.offered_slot_start,
                Appointment.status.in_(("booked", "checked_in"))))).first()
            if not taken:
                await offer_slot(s, w.department_code, w.offered_doctor_id, w.offered_slot_start, exclude=w.id)
            n += 1
        await s.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < utcnow() - IDEMPOTENCY_TTL))
        await s.commit()
    if n:
        log.info("waitlist.offers_expired", extra={"count": n})
    return n


async def maintenance_loop(ctx: ServiceContext) -> None:
    interval = getattr(ctx.settings, "maintenance_interval_seconds", 30.0)
    while True:
        try:
            await expire_offers_once(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("waitlist.maintenance_failed")
        await asyncio.sleep(interval)
