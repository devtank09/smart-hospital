"""Generic Alembic env runner. A service's migrations/env.py is just::

    from app.db_models import *  # noqa: register models
    from sh_common.migrations_env import run
    run()
"""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

import sh_common.models  # noqa: F401  (shared tables)
from sh_common.db import Base


def run() -> None:
    url = os.environ.get("DATABASE_URL") or context.config.get_main_option("sqlalchemy.url")
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
        return

    def _do(conn):
        context.configure(connection=conn, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()

    async def _main():
        engine = create_async_engine(url)
        async with engine.connect() as conn:
            await conn.run_sync(_do)
        await engine.dispose()

    asyncio.run(_main())
