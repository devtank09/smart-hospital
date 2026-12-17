# notification-service (NOT-1)

Owns templates and scheduled notifications (docs/03 §10). Consumes appointment, lab, pharmacy, bed and
billing events; produces none.

- Every row has a unique `idempotency_key` (`appt:<id>:confirmed|reminder_24h|reminder_2h|cancelled`,
  `appt:<id>:<kind>:<event_id>` after a reschedule, `critical:<event_id>`, `result:<order>:<ref>`,
  `stock:<event_id>`, `adm:<id>:admitted|discharge_instructions`, `inv:<id>:ready`, `pay:<id>:receipt`),
  inserted with `ON CONFLICT DO NOTHING` — repeated events never create or send twice.
- Handlers only schedule; the sender loop (`SENDER_POLL_SECONDS`, default 5) claims due rows with
  `FOR UPDATE SKIP LOCKED`. `in_app` = mark sent; `sms`/`email` go to the mock provider after resolving the
  masked contact from Patient `GET /v1/patients/{id}/contact` with a system token. Contacts are never stored
  in payloads or logs.
- Failures (`MOCK_PROVIDER_FAILURE_RATE`, default 0.05) retry after 1, 2, 4, 8, 16 min
  (`NOTIFY_MAX_RETRIES=5`); the next failure marks the row `failed` and writes a `failed_work` row.
- `GET /mock/outbox` (local/test only) shows the mock provider's sent log.
- Settings: `PATIENT_URL`, `IDENTITY_URL`, `SYSTEM_CLIENT_ID`, `SYSTEM_CLIENT_SECRET`, `SENDER_ENABLED`.

Run: `uvicorn app.main:create_app --factory` · Tests: `python -m uv run --all-packages pytest -q`
