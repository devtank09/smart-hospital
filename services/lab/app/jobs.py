"""Startup seed and the critical-alert lateness checker (ADR-014, ADR-023)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db_models import CriticalAlert, ReferenceRange, TestCatalog
from app.domain import SEED_TESTS
from sh_common.db import utcnow
from sh_common.telemetry import M

log = logging.getLogger(__name__)


def _d(v: float | None) -> Decimal | None:
    return None if v is None else Decimal(str(v))


async def seed_catalog(ctx) -> None:
    """Seed the synthetic test catalogue and reference ranges if empty."""
    async with ctx.db.sessionmaker() as s:
        if (await s.execute(select(func.count()).select_from(TestCatalog))).scalar_one():
            return
        for code, name, group, unit, price, *_ranges in SEED_TESTS:
            s.add(TestCatalog(code=code, name=name, test_group=group, unit=unit, price=Decimal(str(price))))
        await s.flush()
        for code, *_rest, low, high, clow, chigh in SEED_TESTS:
            s.add(ReferenceRange(test_code=code, sex=None, age_min=0, age_max=150, low=_d(low), high=_d(high),
                                 critical_low=_d(clow), critical_high=_d(chigh)))
        await s.commit()
        log.info("lab.catalog.seeded", extra={"count": len(SEED_TESTS)})


async def mark_late_alerts(sessionmaker: async_sessionmaker, target_sec: float) -> int:
    """Mark alerts still 'sent' after ``target_sec`` as 'late'. Safe across replicas (SKIP LOCKED)."""
    cutoff = utcnow() - timedelta(seconds=target_sec)
    async with sessionmaker() as s:
        rows = (await s.execute(
            select(CriticalAlert).where(CriticalAlert.status == "sent", CriticalAlert.sent_at <= cutoff)
            .order_by(CriticalAlert.sent_at).limit(100).with_for_update(skip_locked=True))).scalars().all()
        for a in rows:
            a.status = "late"
        await s.commit()
    for a in rows:
        M.lab_critical_alerts.add(1, {"status": "late"})
        log.error("lab.critical_alert.late", extra={"resource_type": "critical_alert", "resource_id": str(a.id),
                                                     "status": "late", "target": target_sec})
    return len(rows)


async def critical_checker(ctx) -> None:
    settings = ctx.settings
    while True:
        await mark_late_alerts(ctx.db.sessionmaker, settings.critical_ack_target_sec)
        await asyncio.sleep(settings.critical_check_interval_sec)
