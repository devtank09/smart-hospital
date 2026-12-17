"""pharmacy-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import db_models  # noqa: F401  (register tables)
from app.api import router
from app.db_models import Drug, Stock
from app.domain import SEED_DRUGS, drug_uuid
from app.handlers import HANDLERS
from sh_common.app import ServiceContext, create_service_app
from sh_common.config import ServiceSettings

log = logging.getLogger(__name__)


class Settings(ServiceSettings):
    service_name: str = "pharmacy-service"
    topic_name: str = "pharmacy-events"
    subscription_name: str = "pharmacy"
    consume_topics: str = "emr-events"
    seed_catalogue: bool = True


async def seed_catalogue(ctx: ServiceContext) -> None:
    """Seed the synthetic drug catalogue + opening stock when the drugs table is empty."""
    if not getattr(ctx.settings, "seed_catalogue", True):
        return
    async with ctx.db.sessionmaker() as s:
        if (await s.execute(select(func.count()).select_from(Drug))).scalar_one() > 0:
            return
        for d in SEED_DRUGS:
            did = drug_uuid(d.code)
            s.add(Drug(id=did, code=d.code, name=d.name, generic_name=d.generic_name, category=d.category,
                       drug_class=d.drug_class, form=d.form, strength=d.strength, max_daily_dose=d.max_daily_dose,
                       unit=d.unit, price=d.price, reorder_level=d.reorder_level))
        for d in SEED_DRUGS:
            s.add(Stock(drug_id=drug_uuid(d.code), quantity=d.stock, version=1))
        try:
            await s.commit()
        except IntegrityError:  # another replica seeded concurrently
            await s.rollback()
            return
        log.info("pharmacy.catalogue_seeded", extra={"count": len(SEED_DRUGS)})


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router], handlers=HANDLERS,
                              on_startup=[seed_catalogue])
