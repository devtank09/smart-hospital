"""Orchestrator entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

import asyncio
import logging

from app import (
    db_models,  # noqa: F401  (register tables)
    service,
)
from app.api import card_router, router
from app.graph import build_graph
from app.handlers import HANDLERS, bind_runtime
from app.integrations import A2AGateway, HttpExecutor, HttpNotifier
from app.runtime import Runtime, Settings
from sh_common.app import ServiceContext, create_service_app
from sh_common.auth import SystemTokenProvider

log = logging.getLogger(__name__)

__all__ = ["Settings", "create_app"]


def checkpoint_conninfo(database_url: str) -> str:
    """psycopg conninfo from the SQLAlchemy URL (strip the +asyncpg driver)."""
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _system_token(settings: Settings):
    provider = SystemTokenProvider(settings.identity_url, settings.system_client_id,
                                   settings.system_client_secret)

    async def get() -> str:
        if not settings.system_client_id:
            raise RuntimeError("SYSTEM_CLIENT_ID not configured")
        return await provider.token()

    return get


def _router_llm(settings: Settings):
    if not settings.router_llm:
        return None
    try:
        from sh_agents.llm import get_llm  # type: ignore[attr-defined]

        return get_llm()
    except Exception:  # noqa: BLE001 — optional; keyword router still works
        log.warning("router.llm_unavailable")
        return None


def create_app(settings: Settings | None = None):
    settings = settings or Settings()
    holder: dict = {}

    async def startup(ctx: ServiceContext) -> None:
        if settings.checkpointer == "postgres":
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            from psycopg.rows import dict_row
            from psycopg_pool import AsyncConnectionPool

            pool = AsyncConnectionPool(checkpoint_conninfo(settings.database_url), max_size=10, open=False,
                                       kwargs={"autocommit": True, "prepare_threshold": 0,
                                               "row_factory": dict_row})
            await pool.open()
            saver = AsyncPostgresSaver(pool)
            await saver.setup()
            holder["pool"] = pool
        else:
            from langgraph.checkpoint.memory import InMemorySaver

            saver = InMemorySaver()
        rt = Runtime(settings=settings, sessionmaker=ctx.db.sessionmaker,
                     gateway=A2AGateway(settings.agent_urls(), timeout=settings.agent_timeout_seconds),
                     notifier=HttpNotifier(settings.notification_url),
                     executor=HttpExecutor(settings.emr_url, settings.lab_url, settings.billing_url,
                                           settings.pharmacy_url),
                     system_token=_system_token(settings), router_llm=_router_llm(settings))
        rt.graph = build_graph(saver)
        ctx.extra["runtime"] = rt
        bind_runtime(rt)

    async def pool_keeper(ctx: ServiceContext) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            if holder.get("pool") is not None:
                await holder["pool"].close()

    async def approval_expiry_loop(ctx: ServiceContext) -> None:
        while True:
            await asyncio.sleep(settings.approval_sweep_seconds)
            n = await service.expire_due(ctx.extra["runtime"])
            if n:
                log.info("approval.sweep", extra={"count": n})

    async def retention_loop(ctx: ServiceContext) -> None:
        while True:
            n = await service.purge_old_messages(ctx.extra["runtime"])
            if n:
                log.info("conversation.retention_purge", extra={"count": n})
            await asyncio.sleep(settings.retention_sweep_seconds)

    return create_service_app(settings, routers=[router, card_router], handlers=HANDLERS,
                              background=[pool_keeper, approval_expiry_loop, retention_loop],
                              on_startup=[startup], title="orchestrator")
