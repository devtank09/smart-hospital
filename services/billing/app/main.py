"""billing-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import db_models, service  # noqa: F401  (register tables)
from app.api import router
from app.db_models import Tariff
from app.domain import seed_tariffs
from app.handlers import HANDLERS
from sh_common.app import ServiceContext, create_service_app

log = logging.getLogger(__name__)


class Settings(service.BillingSettings):
    pass


async def seed_tariff_table(ctx: ServiceContext) -> None:
    """Insert any missing seed tariffs (existing prices are never overwritten)."""
    async with ctx.db.sessionmaker() as s:
        existing = set((await s.execute(select(Tariff.code))).scalars())
        added = 0
        for t in seed_tariffs(str(ctx.settings.default_drug_price)):
            if t.code not in existing:
                s.add(Tariff(code=t.code, description=t.description, price=t.price, claim_code=t.claim_code))
                added += 1
        try:
            await s.commit()
        except IntegrityError:  # another replica seeded concurrently
            await s.rollback()
            return
        if added:
            log.info("billing.tariffs_seeded", extra={"count": added})


def create_app(settings: Settings | None = None):
    settings = settings or Settings()
    service.configure(settings)
    return create_service_app(settings, routers=[router], handlers=HANDLERS, on_startup=[seed_tariff_table])
