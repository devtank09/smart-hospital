# lab-service

Lab work queue, results and flagging, critical alerts and patient explanations (docs/03 §6, ADR-014).

- Consumes `LabOrdered`; produces (outbox → `lab-events`) `LabResultReady` and, in the same transaction,
  `CriticalLabValueDetected` for critical values.
- Synthetic test catalogue + reference ranges are seeded on startup when empty (`app/domain.py`).
- Background loop (ADR-023) marks alerts still `sent` after `CRITICAL_ACK_TARGET_SEC` (default 300) as
  `late` → `sh.lab.critical_alerts{status=late}` + log `lab.critical_alert.late`.
- Patients see a result only after a doctor releases its explanation. Lab values are never logged.
- Run: `uvicorn app.main:create_app --factory` · Tests: `python -m uv run --all-packages pytest -q`.
