"""Idempotent event consumer base (docs/04 §6).

Handlers: ``async def handler(session: AsyncSession, event: dict) -> None`` where ``event`` is the
validated envelope (``event["data"]`` validated against its model). The handler runs in the same
transaction that records ``processed_events``. Raise ``NonRetryable`` (or any 4xx AppError) to dead-letter.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from opentelemetry.propagate import extract
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sh_common.context import correlation_id_var, patient_ref_var
from sh_common.errors import AppError
from sh_common.events import EventEnvelope, validate_data
from sh_common.models import FailedWork, ProcessedEvent
from sh_common.telemetry import M, tracer

log = logging.getLogger(__name__)
Handler = Callable[[AsyncSession, dict], Awaitable[None]]


class NonRetryable(Exception):
    """Raise from a handler to dead-letter the message immediately."""


class InvalidEvent(NonRetryable):
    pass


def parse_and_validate(raw: str | bytes | dict) -> dict:
    body = raw if isinstance(raw, dict) else json.loads(raw)
    env = EventEnvelope.model_validate(body).model_dump(mode="json")
    env["data"] = validate_data(env["event_type"], env["data"])
    return env


class EventConsumer:
    def __init__(self, sessionmaker: async_sessionmaker, service: str, handlers: dict[str, Handler],
                 subscriptions: list[tuple[str, str]] | None = None, sb_client=None) -> None:
        self.sessionmaker, self.service, self.handlers = sessionmaker, service, handlers
        self.subscriptions = subscriptions or []
        self.sb = sb_client

    async def handle(self, raw, delivery_count: int = 1) -> str:
        """Process one message body. Returns 'processed' | 'duplicate' | 'ignored'. Raises on failure."""
        try:
            env = parse_and_validate(raw)
        except (ValidationError, ValueError, json.JSONDecodeError) as e:
            raise InvalidEvent(f"invalid envelope: {type(e).__name__}") from e
        etype = env["event_type"]
        handler = self.handlers.get(etype)
        ctx = extract({"traceparent": env["traceparent"]}) if env.get("traceparent") else None
        tok_c = correlation_id_var.set(env["correlation_id"])
        tok_p = patient_ref_var.set(env.get("patient_ref"))
        try:
            with tracer.start_as_current_span("event.consume", context=ctx) as span:
                span.set_attribute("event_type", etype)
                span.set_attribute("event_id", env["event_id"])
                span.set_attribute("delivery_count", delivery_count)
                span.set_attribute("correlation_id", env["correlation_id"])
                if handler is None:
                    return "ignored"
                eid = uuid.UUID(env["event_id"])
                async with self.sessionmaker() as s:
                    if await s.get(ProcessedEvent, eid) is not None:
                        log.info("event.duplicate", extra={"event_type": etype, "event_id": env["event_id"]})
                        return "duplicate"
                    await handler(s, env)
                    s.add(ProcessedEvent(event_id=eid, event_type=etype))
                    await s.commit()
                M.events_consumed.add(1, {"event_type": etype, "service": self.service})
                occurred = datetime.fromisoformat(env["occurred_at"].replace("Z", "+00:00"))
                M.events_latency_ms.record((datetime.now(UTC) - occurred).total_seconds() * 1000,
                                           {"event_type": etype})
                log.info("event.consumed", extra={"event_type": etype, "event_id": env["event_id"]})
                return "processed"
        finally:
            correlation_id_var.reset(tok_c)
            patient_ref_var.reset(tok_p)

    async def _dead_letter(self, receiver, msg, etype: str, code: str) -> None:
        await receiver.dead_letter_message(msg, reason=code, error_description=code)
        M.events_dead_lettered.add(1, {"event_type": etype, "service": self.service})
        log.error("event.dead_lettered", extra={"error_code": "EVENT_DEAD_LETTER", "event_type": etype,
                                                "reason": code})
        async with self.sessionmaker() as s:
            s.add(FailedWork(kind="dead_letter", ref=str(msg.message_id), error_code=code,
                             detail={"event_type": etype}))
            await s.commit()

    async def _run_subscription(self, topic: str, sub: str) -> None:
        while True:
            try:
                async with self.sb.get_subscription_receiver(topic_name=topic, subscription_name=sub,
                                                             max_wait_time=5) as receiver:
                    while True:
                        msgs = await receiver.receive_messages(max_message_count=10, max_wait_time=5)
                        for msg in msgs:
                            etype = _etype(msg)
                            try:
                                await self.handle(b"".join(msg.body), msg.delivery_count or 1)
                                await receiver.complete_message(msg)
                            except InvalidEvent:
                                await self._dead_letter(receiver, msg, etype, "VALIDATION_ERROR")
                            except NonRetryable as e:
                                await self._dead_letter(receiver, msg, etype, str(e)[:60] or "NON_RETRYABLE")
                            except AppError as e:
                                if e.http_status < 500:
                                    await self._dead_letter(receiver, msg, etype, e.code)
                                else:
                                    log.warning("event.retry", extra={"event_type": etype, "error_code": e.code})
                                    await receiver.abandon_message(msg)
                            except Exception:
                                log.exception("event.handler_error", extra={"event_type": etype})
                                await receiver.abandon_message(msg)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("event.receiver_error", extra={"topic": topic})
                await asyncio.sleep(5)

    async def run(self) -> None:
        await asyncio.gather(*(self._run_subscription(t, s) for t, s in self.subscriptions))


def _etype(msg) -> str:
    props = msg.application_properties or {}
    v = props.get(b"event_type", props.get("event_type", "unknown"))
    return v.decode() if isinstance(v, bytes) else str(v)


async def already_processed(session: AsyncSession, event_id: str) -> bool:
    return (await session.execute(select(ProcessedEvent).where(
        ProcessedEvent.event_id == uuid.UUID(event_id)))).first() is not None
