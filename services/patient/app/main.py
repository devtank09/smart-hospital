"""patient-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

from app import db_models  # noqa: F401  (register tables)
from app.api import router
from sh_common.app import create_service_app
from sh_common.config import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "patient-service"
    topic_name: str = "patient-events"
    default_phone_country_code: str = "+91"


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router])
