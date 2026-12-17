import asyncio

import httpx
import httpx2
import pytest
from sh_agents.tools import McpToolClient

from app import runtime
from app.main import create_app
from sh_common.http import ServiceClient


class Backend:
    """Records backend requests per service and answers from ``routes[(method, path)]``."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], tuple[int, object]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.routes.get((request.method, request.url.path), (200, {"ok": True}))
        return httpx.Response(status, json=body)


@pytest.fixture
def backend():
    b = Backend()
    for svc in runtime.SERVICE_URL_ENV:
        c = ServiceClient(f"http://{svc}", svc, retries=0)
        c._client = httpx.AsyncClient(base_url=f"http://{svc}", transport=httpx.MockTransport(b.handler))
        runtime.set_client(svc, c)
    yield b
    runtime._clients.clear()


@pytest.fixture
async def mcp_app():
    # enter + exit the lifespan in ONE task (anyio cancel scopes must not cross tasks)
    app = create_app()
    started, stop = asyncio.Event(), asyncio.Event()

    async def runner():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(runner())
    await started.wait()
    yield app
    stop.set()
    await task


@pytest.fixture
def tool_client(mcp_app):
    def make(token: str = "tok-123") -> McpToolClient:
        def factory(headers):
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app), base_url="http://mcp",
                                      headers=headers)
        return McpToolClient(token, base_url="http://mcp", http_client_factory=factory)
    return make
