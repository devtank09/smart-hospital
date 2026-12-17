"""Transactional outbox (docs/04 §5).

``await publish_event(session, "AppointmentBooked", data, patient_id=...)`` inside the same transaction as
the business change. The ``OutboxRelay`` loop publishes pending rows to Service Bus.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

from opentelemetry.propagate import extract, inject
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sh_common.context import get_correlation_id
from sh_common.db import utcnow
from sh_common.events import TOPIC_OF, validate_data
from sh_common.models import FailedWork, Outbox
from sh_common.privacy import patient_ref
from sh_common.telemetry import M, observable_gauge, tracer

log = logging.getLogger(__name__)
_producer = "unknown-service"
MAX_ATTEMPTS = 10


def configure(producer: str) -> None:
    global _producer
    _producer = producer


def current_traceparent() -> str | None:
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier.get("traceparent")


def build_envelope(event_type: str, data: dict, patient_id=None, correlation_id: str | None = None) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "event_version": 1,
        "occurred_at": utcnow().isoformat().replace("+00:00", "Z"),
        "producer": _producer,
        "correlation_id": correlation_id or get_correlation_id(),
        "traceparent": current_traceparent(),
        "patient_ref": patient_ref(patient_id),
        "data": validate_data(event_type, data),
    }


async def publish_event(session: AsyncSession, event_type: str, data: dict, patient_id=None,
                        correlation_id: str | None = None) -> dict:
    """Add an event to the outbox in the caller's transaction. Returns the envelope."""
    env = build_envelope(event_type, data, patient_id, correlation_id)
    session.add(Outbox(event_id=uuid.UUID(env["event_id"]), event_type=event_type,
                       topic=TOPIC_OF[event_type], payload=env))
    return env


class OutboxRelay:
    def __init__(self, sessionmaker: async_sessionmaker, sb_client, service: str, poll: float = 0.5) -> None:
        self.sessionmaker, self.sb, self.service, self.poll = sessionmaker, sb_client, service, poll
        self._pending = 0
        self._senders: dict = {}
        observable_gauge("sh.outbox.pending", lambda: [(self._pending, {"service": self.service})])

    async def _sender(self, topic: str):
        if topic not in self._senders:
            self._senders[topic] = self.sb.get_topic_sender(topic_name=topic)
        return self._senders[topic]

    async def run_once(self) -> int:
        from azure.servicebus import ServiceBusMessage

        sent = 0
        async with self.sessionmaker() as s:
            rows = (await s.execute(
                select(Outbox).where(Outbox.status == "pending").order_by(Outbox.created_at).limit(50)
                .with_for_update(skip_locked=True))).scalars().all()
            for row in rows:
                env = row.payload
                ctx = extract({"traceparent": env["traceparent"]}) if env.get("traceparent") else None
                with tracer.start_as_current_span("event.publish", context=ctx) as span:
                    span.set_attribute("event_type", row.event_type)
                    span.set_attribute("event_id", str(row.event_id))
                    try:
                        msg = ServiceBusMessage(
                            json.dumps(env), message_id=str(row.event_id), subject=row.event_type,
                            content_type="application/json",
                            application_properties={"event_type": row.event_type, "event_version": 1,
                                                    "correlation_id": env.get("correlation_id", ""),
                                                    "traceparent": env.get("traceparent") or ""})
                        sender = await self._sender(row.topic)
                        await sender.send_messages(msg)
                        row.status, row.sent_at = "sent", utcnow()
                        M.events_published.add(1, {"event_type": row.event_type, "service": self.service})
                        sent += 1
                    except Exception as e:  # noqa: BLE001
                        row.attempts += 1
                        span.set_attribute("error.code", "EVENT_PUBLISH_FAILED")
                        log.warning("event.publish_failed", extra={"error_code": "EVENT_PUBLISH_FAILED",
                                                                   "event_type": row.event_type,
                                                                   "attempts": row.attempts})
                        if row.attempts >= MAX_ATTEMPTS:
                            row.status = "failed"
                            s.add(FailedWork(kind="outbox", ref=str(row.event_id),
                                             error_code="EVENT_PUBLISH_FAILED", detail={"err": type(e).__name__}))
                        break  # keep ordering; retry later
            self._pending = (await s.execute(
                select(func.count()).select_from(Outbox).where(Outbox.status == "pending"))).scalar_one()
            await s.commit()
        return sent

    async def run(self) -> None:
        backoff = self.poll
        while True:
            try:
                n = await self.run_once()
                backoff = self.poll if n or self._pending == 0 else min(backoff * 2, 10)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("outbox.relay_error", extra={"error_code": "EVENT_PUBLISH_FAILED"})
                backoff = min(backoff * 2, 10)
            await asyncio.sleep(backoff)

    async def close(self) -> None:
        for s in self._senders.values():
            await s.close()
