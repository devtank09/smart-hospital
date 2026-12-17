"""Reusable async test client factory for services (used from each service's tests/conftest.py)."""

from __future__ import annotations

from contextlib import asynccontextmanager

import httpx

from sh_common.testing import fresh_database, test_env


@asynccontextmanager
async def service_client(create_app, settings_cls, service: str, db_name: str, **extra):
    url = await fresh_database(db_name)
    env = {k.lower(): v for k, v in test_env(service, url, **extra).items()}
    settings = settings_cls(**env)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            client.app = app  # type: ignore[attr-defined]
            yield client
