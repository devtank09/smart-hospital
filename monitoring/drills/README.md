# Incident Drills

These are the drills from [docs/07 §12](../../docs/07-observability-spec.md). For each drill, record the **detection, diagnosis and recovery
times** plus screenshots (alert email, workbook panel, trace) using [drill-report-template.md](drill-report-template.md).
Save each report as `drill-<n>-<yyyy-mm-dd>.md` with its screenshots in `drill-<n>-assets/`. After the drills, write
**one post-incident review** with [post-incident-review-template.md](post-incident-review-template.md).

Target: **time to detect ≤ 5 min** (SLO). Run the drills in the dev environment only. Revert every fault afterwards.

```bash
RG=rg-smarthospital-dev
```

## Drill 1: stop `lab-service`
- **Inject:** `az containerapp update -n lab-service -g $RG --min-replicas 0 --max-replicas 0`. Alternatively, deactivate the active revision with `az containerapp revision deactivate`.
- **Generate load:** order labs (EMR `LabOrdered`) and post results through the scenarios script.
- **Expected signals:** [event-backlog](../runbook.md#event-backlog) alert on `emr-events`, rising DLQ/backlog (dashboard 4), rising lab turnaround (dashboard 3), EMR → Lab call failures (dashboard 2, `DEP_UNAVAILABLE`).
- **Recover:** `az containerapp update -n lab-service -g $RG --min-replicas 1 --max-replicas 3`. The backlog drains. Check that the published and consumed counts match and that no events were lost (query 06, query 11).

## Drill 2: slow the appointment DB
- **Inject:** Hold a long lock: `BEGIN; LOCK TABLE appointments IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(900);` in the `appointment` database. Alternatively, run a heavy query loop.
- **Expected signals:** [booking-latency](../runbook.md#booking-latency) and, possibly, [database-pressure](../runbook.md#database-pressure). Slow `db.query` spans in the end-to-end transaction view.
- **Recover:** Cancel the session (`SELECT pg_terminate_backend(<pid>)`). Compare p95 before and after (query 07).

## Drill 3: wrong `CHAT_DEPLOYMENT` for Concierge
- **Inject:** `az containerapp update -n agent-concierge -g $RG --set-env-vars CHAT_DEPLOYMENT=does-not-exist`
- **Expected signals:** `sh.agent.runs{status=failed}` and `sh.llm.errors` (dashboard 5). The user sees the friendly "AI unavailable" fallback. Booking through the portal still works.
- **Recover:** Set the correct deployment name, which creates a new revision. Agent runs return to `ok`.

## Drill 4: 20 requests with an expired or forged token
- **Inject:** `for i in $(seq 20); do curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer <forged>" https://<apim>/api/patient/v1/patients/<id>; done`
- **Expected signals:** `sh.auth.failures` by reason, 401/403s (dashboard 6), the [suspicious-access](../runbook.md#suspicious-access) alert and audit rows.
- **Recover:** Block the source IP in APIM. Confirm that no data was returned: every response is 401 or 403, and no `200` appears for that source.

## Drill 5: malformed event published to a topic
- **Inject:** Send a message with an invalid envelope (missing `event_id`) and `event_type=LabResultReady` to `lab-events` (Service Bus Explorer or a small script).
- **Expected signals:** The consumer dead-letters the message with reason `VALIDATION_ERROR`. `sh.events.dead_lettered` rises. The [dead-letter-messages](../runbook.md#dead-letter-messages) alert fires. A `failed_work` row is created.
- **Recover:** Fix the producer or validation. Re-drive only the valid messages. Discard the malformed one and record why.

## Results summary

| Drill | Date | Detected (min) | Diagnosed (min) | Recovered (min) | Alert fired | Report |
|---|---|---|---|---|---|---|
| 1 | | | | | | |
| 2 | | | | | | |
| 3 | | | | | | |
| 4 | | | | | | |
| 5 | | | | | | |
