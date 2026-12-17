#!/usr/bin/env bash
# Autogenerate an Alembic revision for a service against a throwaway DB on the test Postgres.
# Usage: scripts/new_migration.sh <service_dir_name> "<message>"
set -euo pipefail
svc="$1"; msg="${2:-initial}"
root="$(cd "$(dirname "$0")/.." && pwd)"
db="mig_${svc}"
pyexec="python -m uv run --all-packages"
$pyexec python - <<EOF
import asyncio, asyncpg
async def m():
    c = await asyncpg.connect("postgresql://postgres:postgres@localhost:55432/postgres")
    await c.execute('DROP DATABASE IF EXISTS "$db" WITH (FORCE)'); await c.execute('CREATE DATABASE "$db"')
    await c.close()
asyncio.run(m())
EOF
cd "$root/services/$svc"
DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:55432/$db" $pyexec alembic upgrade head
DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:55432/$db" $pyexec alembic revision --autogenerate -m "$msg"
DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:55432/$db" $pyexec alembic upgrade head
echo "migration created and applied cleanly for $svc"
