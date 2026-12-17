"""doctor-staff-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

from app import db_models  # noqa: F401  (register tables)
from app.api import router
from app.handlers import HANDLERS
from sh_common.app import create_service_app
from sh_common.config import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "doctor-staff-service"
    subscription_name: str = "doctor-staff"
    consume_topics: str = "appointment-events"


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router], handlers=HANDLERS)
