"""Seed data, occupancy computation and the cached snapshot behind the `sh.beds.occupancy_ratio` gauge."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Bed, Ward
from app.domain import SEED_WARDS, ratio
from sh_common.telemetry import observable_gauge

log = logging.getLogger(__name__)

# ward_code -> ratio; read by the observable gauge callback (no DB access from the metrics thread).
SNAPSHOT: dict[str, float] = {}


def _gauge_points():
    return [(v, {"ward": k}) for k, v in SNAPSHOT.items()]


_registered = False


def register_gauge() -> None:
    global _registered
    if not _registered:
        observable_gauge("sh.beds.occupancy_ratio", _gauge_points)
        _registered = True


async def compute(s: AsyncSession) -> list[dict]:
    occupied = func.sum(case((Bed.status == "occupied", 1), else_=0))
    q = (select(Ward.code, Ward.type, func.count(Bed.id), occupied)
         .join(Bed, Bed.ward_id == Ward.id, isouter=True).group_by(Ward.code, Ward.type).order_by(Ward.code))
    out = []
    for code, wtype, beds, occ in (await s.execute(q)).all():
        occ = int(occ or 0)
        out.append({"ward_code": code, "ward_type": wtype, "capacity": int(beds), "occupied": occ,
                    "ratio": ratio(occ, int(beds))})
    SNAPSHOT.update({r["ward_code"]: r["ratio"] for r in out})
    return out


async def seed(ctx) -> None:
    """Create the 6 wards / 300 beds on first start (idempotent, replica-safe via unique codes)."""
    async with ctx.db.sessionmaker() as s:
        if (await s.execute(select(func.count()).select_from(Ward))).scalar_one():
            return
        try:
            for code, name, wtype, cap in SEED_WARDS:
                w = Ward(code=code, name=name, type=wtype, capacity=cap)
                s.add(w)
                await s.flush()
                for i in range(1, cap + 1):
                    s.add(Bed(ward_id=w.id, label=f"{code}-{i:03d}"))
            await s.commit()
            log.info("beds.seeded", extra={"count": sum(w[3] for w in SEED_WARDS)})
        except IntegrityError:
            await s.rollback()  # another replica seeded concurrently


async def startup(ctx) -> None:
    await seed(ctx)
    register_gauge()
    await refresh(ctx)


async def refresh(ctx) -> None:
    async with ctx.db.sessionmaker() as s:
        await compute(s)


async def occupancy_loop(ctx) -> None:
    """Background loop (ADR-023): refresh the cached occupancy snapshot for the gauge."""
    while True:
        try:
            await refresh(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("beds.occupancy_refresh_failed", extra={"error_code": "DB_ERROR"})
        await asyncio.sleep(ctx.settings.occupancy_refresh_seconds)
