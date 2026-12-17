# Progress Log — snapshot 2026-12-17 (work paused on user request)

Read this first when resuming. Specs are in `docs/00–10`; this file records **what is built and verified**.

## Verified done (tests + ruff re-run by the lead, not just reported by builders)

| Area | Path | Tests | Notes |
|---|---|---|---|
| Shared package | `common/sh_common` | 8 | app factory, auth (RS256/JWKS, require_role, patient scope), outbox + relay, idempotent consumer + DLQ, events contracts (`events.py` = single source), resilient HTTP client (retry/CB), JSON logging (PII denylist), telemetry (all `sh.*` metrics), audit, migrations env, test helpers |
| Identity | `services/identity` | 9 | login/argon2/lockout, client-credentials system tokens, JWKS + openid-configuration, demo users |
| Patient | `services/patient` | 10 | duplicate check (T12), scope 403 + denied audit (T2), minimal view, contact history |
| Doctor & Staff | `services/doctor_staff` | 4 | reference template service |
| Appointment | `services/appointment` | 8 | **T1** (20 parallel → 1×201, 19×409), idempotency key, waitlist (T14), walk-in, stats; k6 script `tests/load/booking.js` |
| EMR | `services/emr` | 9 | composite encounter view, note history (T16), orders/prescriptions/summaries |
| Lab | `services/lab` | 16 | flagging, critical event same txn (T4), ack + lateness checker, explanation release |
| Pharmacy | `services/pharmacy` | 12 | allergy rule with source (T6), reorder crossing once (T17), dispense rules |
| Billing | `services/billing` | 6 | event charges, IPD saga + compensation, reconcile (T18), precheck (T7), PDF |
| Bed & Ward | `services/bed_ward` | 7 | 300 beds, concurrent admit (T15), occupancy gauge |
| Notification | `services/notification` | 8 | reminders 24h/2h, idempotent (T13), sender exactly-once (T3), retry → failed_work |
| Web UI | `web/` | lint/typecheck/build clean | all role screens; API assumptions listed in `web/README.md` |
| Infra / monitoring / CI | `infra/`, `monitoring/`, `.github/workflows/` | `az bicep build` clean, JSON/YAML valid | **nothing deployed to Azure**; cost estimate `docs/reports/azure-cost-estimate.md` (~$60–110/mo) |
| Event catalogue | `events/` | `--check` passes | exported JSON Schemas from `sh_common.events` |

Every service has: Dockerfile (non-root, healthcheck, pinned via `constraints.txt`), README, Alembic initial migration.
All 10 service images build with `docker compose build` (verified).

## In progress when paused (builders stopped mid-way — UNVERIFIED, review before trusting)

| Area | State on disk |
|---|---|
| `agents/common/sh_agents` | contract by lead: `models.py`, `base.py`, `interfaces.py`, `fakes.py`; builder added `config.py`, `a2a.py` (implemented), `llm.py`/`tools.py`/`retrieval.py` status unknown |
| `agents/guardrails` | real implementation present (13 py, 3 test files) — tests not yet run by lead |
| `agents/mcp_servers` | partially written (8 py, 1 test file); builder was on "servers and KQL" |
| `agents/rag` | only package stub; ingest not written. `data/kb/*.md` (9 synthetic docs + SOURCES.md) written |
| 7 specialist agents | each has agent + tests; builder was about to run lint + all tests |
| `agents/orchestrator` | 15 py + tests written; not verified |
| `agents/evaluation` | not started (no files) |

## Not started / next steps (in order)

1. Run `bash scripts/test_all.sh` (needs `docker start sh-test-pg`) — fix agent-layer failures; finish `sh_rag.ingest`, MCP servers, evaluation datasets + runner.
2. Local end-to-end: `docker compose up -d` (collector tag fixed to 0.116.0), then
   `python -m uv run --all-packages python data/seed.py` and `scripts/run_scenarios.py` (S1–S4, T1, T2, agents).
   Platform startup was interrupted before the first full run — expect wiring fixes (Service Bus emulator, env names).
3. Reconcile log field names with workbooks/queries (`client_ip` vs `source_ip`, `audit` value as string).
4. Docs drift to fold into specs (reported by builders): `department_code` in walk-in/waiting list (docs/03 §4),
   charge uniqueness per (event, tariff, ref) (docs/03 §8), patient encounter list for own records (docs/03 §5),
   drug ids = uuid5 of code shared by pharmacy/billing, `PaymentReceived.patient_id` optional (done in code),
   ADR-024 (APIM Consumption + IP restriction, per infra build), single workspace `uv.lock` (ADR-005).
5. **Azure deployment — needs user approval first** (cost): `infra/scripts/deploy.sh`; afterwards
   `infra/scripts/stop-apps.sh` / `teardown.sh`. Then dashboards screenshots, alert drill, test report, demo.

## Deliverables checklist (PDF §12.1)

- [x] Repo + READMEs + layout · [x] OpenAPI-ready services (FastAPI; export `openapi.json` still to run) · [x] event catalogue + schemas
- [x] IaC + CI/CD pipeline (not yet executed) · [~] synthetic data scripts (`data/seed.py`) + KB source list (`data/kb/SOURCES.md`)
- [~] agent layer + design note · [x] monitoring pack authored (6 workbooks, 13 queries, 12 alerts, runbook, error catalogue, drill templates)
- [ ] images in ACR · [ ] dashboards with live data + screenshots · [ ] incident-drill report + PIR · [ ] test report · [ ] demo

## Environment notes
- Python via `python -m uv` (uv installed with pip); workspace venv uses Python 3.11.
- Test Postgres: container `sh-test-pg` on port 55432 (stopped; `docker start sh-test-pg`).
- Run a suite: `cd services/<svc> && python -m uv run --all-packages pytest -q -p no:cacheprovider`.
- Other containers named `codeguardian-*` on this machine are NOT part of this project — leave them alone.
