"""appointment-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

from app import db_models  # noqa: F401  (register tables)
from app.api import router
from app.domain import SlotCatalog
from app.handlers import maintenance_loop
from sh_common.app import ServiceContext, create_service_app
from sh_common.config import ServiceSettings
from sh_common.http import ServiceClient


class Settings(ServiceSettings):
    service_name: str = "appointment-service"
    topic_name: str = "appointment-events"
    doctor_staff_url: str = "http://doctor-staff-service:8000"
    maintenance_interval_seconds: float = 30.0


async def _startup(ctx: ServiceContext) -> None:
    """Injectable dependencies: tests replace ``ctx.extra["doctor_staff"]`` with a fake."""
    settings: Settings = ctx.settings  # type: ignore[assignment]
    ctx.extra.setdefault("doctor_staff", ServiceClient(settings.doctor_staff_url, "doctor-staff-service",
                                                       connect_timeout=1.0, read_timeout=2.0, retries=2))
    ctx.extra.setdefault("slot_catalog", SlotCatalog())


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router], on_startup=[_startup],
                              background=[maintenance_loop])
