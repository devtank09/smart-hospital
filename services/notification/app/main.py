"""notification-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

from app import db_models  # noqa: F401  (register tables)
from app.api import mock_router, router
from app.handlers import HANDLERS
from app.sender import install_defaults, sender_loop
from app.store import seed_templates
from sh_common.app import create_service_app
from sh_common.config import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "notification-service"
    subscription_name: str = "notification"
    consume_topics: str = "patient-events,appointment-events,lab-events,pharmacy-events,bed-events,billing-events"
    patient_url: str = "http://patient-service:8000"
    mock_provider_failure_rate: float = 0.05
    sender_enabled: bool = True
    sender_poll_seconds: float = 5.0  # well inside the 1-minute critical-alert SLO
    notify_max_retries: int = 5  # backoff 1, 2, 4, 8, 16 min, then failed + failed_work


async def _startup(ctx) -> None:
    await seed_templates(ctx)
    install_defaults(ctx)


def create_app(settings: Settings | None = None):
    return create_service_app(settings or Settings(), routers=[router, mock_router], handlers=HANDLERS,
                              on_startup=[_startup], background=[sender_loop])
