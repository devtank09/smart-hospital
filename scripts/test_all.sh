#!/usr/bin/env bash
# Run every test suite + lint. Each service/agent has its own `app` package, so suites run per directory.
# Needs the test Postgres: docker run -d --name sh-test-pg -e POSTGRES_PASSWORD=postgres -p 55432:5432 postgres:16
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
PY="python -m uv run --all-packages"
fail=0; summary=()
run() { # dir
  local d="$1"
  [ -d "$d/tests" ] || [ -n "$(ls "$d"/test_*.py 2>/dev/null)" ] || { summary+=("SKIP $d (no tests)"); return; }
  out=$(cd "$d" && $PY pytest -q -p no:cacheprovider 2>&1 | tail -1)
  if echo "$out" | grep -qE "failed|error|no tests ran"; then fail=1; summary+=("FAIL $d: $out"); else summary+=("ok   $d: $out"); fi
}
for d in common services/* agents/*; do [ -d "$d" ] && run "$d"; done
if $PY ruff check . >/dev/null 2>&1; then summary+=("ok   ruff"); else fail=1; summary+=("FAIL ruff ($($PY ruff check . 2>&1 | tail -1))"); fi
if $PY python scripts/export_event_schemas.py --check >/dev/null; then summary+=("ok   event schemas"); else fail=1; summary+=("FAIL event schemas stale"); fi
if [ "${SKIP_WEB:-0}" != 1 ]; then
  if (cd web && npm run -s lint && npm run -s typecheck && npm run -s build) >/dev/null 2>&1; then summary+=("ok   web"); else fail=1; summary+=("FAIL web"); fi
fi
printf '%s\n' "${summary[@]}"
exit $fail
