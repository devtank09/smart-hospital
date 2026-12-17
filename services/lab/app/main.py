"""lab-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

from app import db_models  # noqa: F401  (register tables)
from app.api import router
from app.handlers import HANDLERS
from app.jobs import critical_checker, seed_catalog
from sh_common.app import create_service_app
from sh_common.config import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "lab-service"
    topic_name: str = "lab-events"
    subscription_name: str = "lab"
    consume_topics: str = "emr-events"
    critical_ack_target_sec: float = 300
    critical_check_interval_sec: float = 15


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router], handlers=HANDLERS,
                              background=[critical_checker], on_startup=[seed_catalog])
