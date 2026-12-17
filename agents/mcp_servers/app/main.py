"""mcp-servers container: all MCP servers mounted at /mcp/<server>/mcp (streamable HTTP, stateless, JSON)."""

from __future__ import annotations

import os
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from app.runtime import RequestHeadersMiddleware, close_clients
from app.servers import SERVERS
from sh_common.errors import install_error_handlers
from sh_common.logging import setup_logging
from sh_common.middleware import CorrelationIdMiddleware
from sh_common.telemetry import setup_telemetry

SERVICE_NAME = os.environ.get("SERVICE_NAME", "mcp-servers")


def create_app() -> FastAPI:
    setup_logging(SERVICE_NAME, os.environ.get("LOG_LEVEL", "INFO"))
    subapps = {name: srv.streamable_http_app(streamable_http_path="/mcp", json_response=True,
                                             stateless_http=True, host="0.0.0.0")
               for name, srv in SERVERS.items()}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_telemetry(SERVICE_NAME, app)
        async with AsyncExitStack() as stack:
            for srv in SERVERS.values():
                await stack.enter_async_context(srv.session_manager.run())
            yield
        await close_clients()

    app = FastAPI(title=SERVICE_NAME, version="1.0", lifespan=lifespan)
    app.add_middleware(RequestHeadersMiddleware)
    app.add_middleware(CorrelationIdMiddleware)
    install_error_handlers(app)

    @app.get("/health", tags=["health"])
    async def health():
        return {"status": "ok", "service": SERVICE_NAME}

    @app.get("/ready", tags=["health"])
    async def ready():
        return {"status": "ready", "servers": sorted(SERVERS)}

    for name, sub in subapps.items():
        app.mount(f"/mcp/{name}", sub)
    return app


app = create_app()
