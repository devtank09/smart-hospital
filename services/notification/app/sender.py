"""Sender loop (ADR-023) and the mock delivery providers (docs/03 §10).

Due rows are claimed with ``FOR UPDATE SKIP LOCKED`` so replicas never send the same row twice. The
contact resolver and provider live in ``ctx.extra`` ("contact_resolver", "provider") so tests inject fakes.
Contact details are resolved at send time, masked, and never stored in ``payload`` or written to logs.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections import deque
from datetime import datetime
from typing import Protocol

from sqlalchemy import select

from app.db_models import Notification, Template
from app.domain import PROVIDER_ERROR, TEMPLATES, mask, render, retry_delay
from sh_common.auth import SystemTokenProvider
from sh_common.db import utcnow
from sh_common.errors import AppError, DependencyUnavailable
from sh_common.http import ServiceClient
from sh_common.models import FailedWork
from sh_common.privacy import patient_ref

log = logging.getLogger(__name__)


class ContactResolver(Protocol):
    async def resolve(self, patient_id: str) -> dict[str, str | None]: ...


class HttpContactResolver:
    """Calls Patient ``GET /v1/patients/{id}/contact`` with a system token; returns masked contacts by channel."""

    def __init__(self, settings) -> None:
        self.client = ServiceClient(settings.patient_url, "patient-service")
        self.tokens = SystemTokenProvider(settings.identity_url, settings.system_client_id,
                                          settings.system_client_secret)

    async def resolve(self, patient_id: str) -> dict[str, str | None]:
        body = await self.client.get(f"/v1/patients/{patient_id}/contact", token=await self.tokens.token()) or {}

        def pick(*names: str) -> str | None:
            for n in names:
                if body.get(n):
                    return str(body[n])
            return None

        return {"sms": mask(pick("phone_masked", "masked_phone", "phone", "masked_contact")),
                "email": mask(pick("email_masked", "masked_email", "email")),
                "preferred_channel": body.get("preferred_channel")}

    async def aclose(self) -> None:
        await self.client.aclose()


class MockProvider:
    """Mock SMS/e-mail gateway: random failures (MOCK_PROVIDER_FAILURE_RATE) and an in-memory sent log."""

    def __init__(self, failure_rate: float = 0.05) -> None:
        self.failure_rate = failure_rate
        self.outbox: deque[dict] = deque(maxlen=500)

    async def send(self, n: Notification, body: str, to: str | None) -> None:
        if self.failure_rate and random.random() < self.failure_rate:
            raise DependencyUnavailable("mock provider failure")
        self.outbox.append({"resource_type": "notification", "resource_id": str(n.id), "channel": n.channel, "to": mask(to),
                            "template_code": n.template_code, "body": body, "sent_at": utcnow().isoformat()})


def install_defaults(ctx) -> None:
    s = ctx.settings
    ctx.extra.setdefault("provider", MockProvider(s.mock_provider_failure_rate))
    ctx.extra.setdefault("contact_resolver", HttpContactResolver(s))


async def _deliver(ctx, n: Notification, body: str) -> None:
    if n.channel == "in_app":
        return  # the in-app inbox is this service's own table: marking it sent delivers it
    to: str | None = None
    if n.recipient_type == "patient":
        contact = await ctx.extra["contact_resolver"].resolve(n.recipient_id)
        to = contact.get(n.channel)
    else:
        to = f"staff:{n.recipient_id}"
    await ctx.extra["provider"].send(n, body, mask(to))


async def run_once(ctx, now: datetime | None = None, batch: int = 50) -> int:
    """Send every due row once. Returns the number sent. Safe to call concurrently (SKIP LOCKED)."""
    now = now or utcnow()
    max_retries = ctx.settings.notify_max_retries
    sent = 0
    async with ctx.db.sessionmaker() as s:
        rows = (await s.execute(
            select(Notification).where(Notification.status == "scheduled", Notification.due_at <= now)
            .order_by(Notification.due_at).limit(batch).with_for_update(skip_locked=True))).scalars().all()
        if not rows:
            return 0
        bodies = {t.code: t.body for t in (await s.execute(select(Template))).scalars()}
        for n in rows:
            body = render(bodies.get(n.template_code) or TEMPLATES.get(n.template_code, ("", n.template_code))[1],
                          n.payload or {})
            pref = patient_ref(n.recipient_id) if n.recipient_type == "patient" else None
            n.attempts += 1
            try:
                await _deliver(ctx, n, body)
            except Exception as e:  # noqa: BLE001 - provider/contact failures are retried
                code = e.code if isinstance(e, AppError) else PROVIDER_ERROR
                n.last_error_code = code
                delay = retry_delay(n.attempts, max_retries)
                if delay is None:
                    n.status = "failed"
                    s.add(FailedWork(kind="notification", ref=str(n.id), error_code=code,
                                     detail={"template_code": n.template_code, "attempts": n.attempts}))
                    log.error("notification.failed", extra={"error_code": code, "resource_type": "notification", "resource_id": str(n.id),
                                                            "attempts": n.attempts, "patient_ref": pref})
                else:
                    n.due_at = now + delay
                    log.warning("notification.retry", extra={"error_code": code, "resource_type": "notification", "resource_id": str(n.id),
                                                             "attempts": n.attempts, "patient_ref": pref})
                continue
            n.status, n.sent_at, n.last_error_code = "sent", utcnow(), None
            sent += 1
            log.info("notification.sent", extra={"resource_type": "notification", "resource_id": str(n.id), "kind": n.template_code,
                                                 "channel": n.channel, "patient_ref": pref})
        await s.commit()
    return sent


async def sender_loop(ctx) -> None:
    while True:
        try:
            if ctx.settings.sender_enabled:
                await run_once(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("notification.sender_error", extra={"error_code": "DB_ERROR"})
        await asyncio.sleep(ctx.settings.sender_poll_seconds)
