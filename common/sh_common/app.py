"""Service application factory: middleware, health/ready, error handlers, telemetry, DB, outbox relay,
event consumer, background loops and the failed-work re-drive router. Keeps every service consistent.

Example::

    settings = Settings()
    app = create_service_app(settings, routers=[api.router], handlers={"LabOrdered": on_lab_ordered},
                             background=[critical_checker])
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request
from sqlalchemy import select

from sh_common import auth as auth_mod
from sh_common import outbox as outbox_mod
from sh_common import privacy
from sh_common.auth import Caller, require_role
from sh_common.config import ServiceSettings
from sh_common.consumer import EventConsumer, Handler
from sh_common.db import Database
from sh_common.errors import ConfigError, NotFound, install_error_handlers
from sh_common.logging import setup_logging
from sh_common.middleware import CorrelationIdMiddleware
from sh_common.models import AuditLog, FailedWork
from sh_common.telemetry import instrument_engine, setup_telemetry

log = logging.getLogger(__name__)
BackgroundTask = Callable[["ServiceContext"], Awaitable[None]]

# Map topic -> event types a service consumes is resolved via sh_common.events.TOPIC_OF


class ServiceContext:
    """Runtime objects available to routers via ``request.app.state.ctx``."""

    def __init__(self, settings: ServiceSettings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self.sb = None
        self.consumer: EventConsumer | None = None
        self.relay: outbox_mod.OutboxRelay | None = None
        self.extra: dict = {}


def get_ctx_dep():
    def _dep(request: Request) -> ServiceContext:
        return request.app.state.ctx

    return _dep


def session_dep():
    async def _dep(request: Request):
        async with request.app.state.ctx.db.sessionmaker() as s:
            yield s

    return _dep


SessionDep = session_dep()
CtxDep = get_ctx_dep()


def _failed_work_router() -> APIRouter:
    r = APIRouter(prefix="/v1/admin/failed-work", tags=["admin"])

    @r.get("")
    async def list_failed(status: str = "open", caller: Caller = Depends(require_role("admin", "sre", "system")),
                          s=Depends(SessionDep)):
        rows = (await s.execute(select(FailedWork).where(FailedWork.status == status)
                                .order_by(FailedWork.id.desc()).limit(100))).scalars().all()
        return {"items": [{"id": w.id, "kind": w.kind, "ref": w.ref, "error_code": w.error_code,
                           "status": w.status, "created_at": w.created_at} for w in rows]}

    @r.post("/{work_id}/redrive")
    async def redrive(work_id: int, caller: Caller = Depends(require_role("admin", "sre", "system")),
                      s=Depends(SessionDep), ctx: ServiceContext = Depends(CtxDep)):
        w = await s.get(FailedWork, work_id)
        if w is None:
            raise NotFound("failed work item not found")
        if w.kind == "outbox":
            import uuid

            from sh_common.models import Outbox

            row = await s.get(Outbox, uuid.UUID(w.ref))
            if row:
                row.status, row.attempts = "pending", 0
        elif w.kind == "dead_letter" and ctx.sb is not None:
            await _redrive_dead_letters(ctx, w.ref)
        w.status = "redriven"
        await s.commit()
        return {"id": w.id, "status": w.status}

    return r


async def _redrive_dead_letters(ctx: ServiceContext, message_id: str) -> None:
    """Move a dead-lettered message back onto its topic (consumers are idempotent)."""
    from azure.servicebus import ServiceBusMessage, ServiceBusSubQueue

    if ctx.consumer is None:
        return
    for topic, sub in ctx.consumer.subscriptions:
        async with ctx.sb.get_subscription_receiver(topic, sub, sub_queue=ServiceBusSubQueue.DEAD_LETTER,
                                                    max_wait_time=3) as rec:
            for msg in await rec.receive_messages(max_message_count=50, max_wait_time=3):
                if str(msg.message_id) == message_id:
                    async with ctx.sb.get_topic_sender(topic) as sender:
                        await sender.send_messages(ServiceBusMessage(
                            b"".join(msg.body), message_id=msg.message_id, subject=msg.subject,
                            application_properties=msg.application_properties,
                            content_type="application/json"))
                    await rec.complete_message(msg)
                    return
                await rec.abandon_message(msg)


def create_service_app(settings: ServiceSettings, routers: Sequence[APIRouter] = (),
                       handlers: dict[str, Handler] | None = None,
                       background: Sequence[BackgroundTask] = (),
                       on_startup: Sequence[Callable[[ServiceContext], Awaitable[None]]] = (),
                       title: str | None = None) -> FastAPI:
    setup_logging(settings.service_name, settings.log_level)
    privacy.configure(settings.patient_ref_hmac_key)
    outbox_mod.configure(settings.service_name)
    if not settings.database_url:
        raise ConfigError("DATABASE_URL is required")
    db = Database(settings.database_url)
    ctx = ServiceContext(settings, db)

    async def _deny_hook(actor: str, role: str, what: str) -> None:
        async with db.sessionmaker() as s:
            s.add(AuditLog(actor_id=actor[:80], actor_role=role or "anonymous", action="deny",
                           resource_type="endpoint", resource_id=what[:80], outcome="denied"))
            await s.commit()

    auth_mod.configure(settings.service_name, settings.jwt_issuer, settings.jwt_audience,
                       settings.jwt_public_key_url, settings.jwt_public_key_pem, deny_hook=_deny_hook)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_telemetry(settings.service_name, app)
        instrument_engine(db.engine)
        if settings.db_auto_create:
            await db.create_all()
        tasks: list[asyncio.Task] = []
        if settings.sb_enabled:
            from sh_common.servicebus import make_client

            ctx.sb = make_client(settings)
            ctx.relay = outbox_mod.OutboxRelay(db.sessionmaker, ctx.sb, settings.service_name,
                                               settings.outbox_poll_seconds)
            tasks.append(asyncio.create_task(ctx.relay.run(), name="outbox-relay"))
            if handlers:
                topics = [t.strip() for t in settings.consume_topics.split(",") if t.strip()]
                subs = [(t, settings.subscription_name) for t in topics]
                ctx.consumer = EventConsumer(db.sessionmaker, settings.service_name, handlers, subs, ctx.sb)
                tasks.append(asyncio.create_task(ctx.consumer.run(), name="consumer"))
        elif handlers:
            ctx.consumer = EventConsumer(db.sessionmaker, settings.service_name, handlers)
        for fn in on_startup:
            await fn(ctx)
        for bg in background:
            tasks.append(asyncio.create_task(_guard(bg, ctx), name=getattr(bg, "__name__", "bg")))
        log.info("service.started", extra={"count": len(tasks)})
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if ctx.relay:
                await ctx.relay.close()
            if ctx.sb:
                await ctx.sb.close()
            await db.dispose()

    app = FastAPI(title=title or settings.service_name, version="1.0", lifespan=lifespan)
    app.state.ctx = ctx
    app.add_middleware(CorrelationIdMiddleware)
    install_error_handlers(app)

    @app.get("/health", tags=["health"])
    async def health():
        return {"status": "ok", "service": settings.service_name}

    @app.get("/ready", tags=["health"])
    async def ready():
        checks: dict[str, str] = {}
        ok = True
        try:
            await db.check()
            checks["database"] = "ok"
        except Exception:
            checks["database"], ok = "fail", False
        if settings.sb_enabled:
            checks["servicebus"] = "ok" if ctx.sb is not None else "fail"
            ok = ok and ctx.sb is not None
        from fastapi.responses import JSONResponse

        return JSONResponse({"status": "ready" if ok else "not_ready", "checks": checks},
                            status_code=200 if ok else 503)

    for r in routers:
        app.include_router(r)
    app.include_router(_failed_work_router())
    return app


async def _guard(fn: BackgroundTask, ctx: ServiceContext) -> None:
    while True:
        try:
            await fn(ctx)
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("background.crashed", extra={"kind": getattr(fn, "__name__", "bg")})
            await asyncio.sleep(5)


def dumps(o) -> str:
    return json.dumps(o, default=str)
