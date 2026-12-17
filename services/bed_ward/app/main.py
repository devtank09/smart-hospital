"""bed-ward-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

from app import db_models  # noqa: F401  (register tables)
from app.api import router
from app.occupancy import occupancy_loop, startup
from sh_common.app import create_service_app
from sh_common.config import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "bed-ward-service"
    topic_name: str = "bed-events"
    occupancy_refresh_seconds: float = 30.0


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router], on_startup=[startup],
                              background=[occupancy_loop])
