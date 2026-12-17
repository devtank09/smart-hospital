# Smart Hospital Platform — Alert Runbook

There is one entry per alert in [`docs/07-observability-spec.md` §8](../docs/07-observability-spec.md). Each entry gives
**meaning → confirm → mitigate → escalate**. Every alert rule in
[`infra/monitoring/alerts.bicep`](../infra/monitoring/alerts.bicep) has a link to its anchor here in its description.
Alerts go to the action group `ag-smarthospital` (email + webhook).

Dashboards (Azure Workbooks, from `infra/monitoring/workbooks/`):
[1 Platform health](../infra/monitoring/workbooks/01-platform-health.json) ·
[2 API and dependencies](../infra/monitoring/workbooks/02-api-dependency-performance.json) ·
[3 Clinical operations](../infra/monitoring/workbooks/03-clinical-operations.json) ·
[4 Messaging and workflow](../infra/monitoring/workbooks/04-messaging-workflow.json) ·
[5 Agents and LLM](../infra/monitoring/workbooks/05-agents-llm.json) ·
[6 Security and audit](../infra/monitoring/workbooks/06-security-audit.json).
Error codes: [error_catalogue.md](error_catalogue.md). Query pack: [queries/](queries/).

General first steps for any alert:
1. Open the alert in Azure Monitor and note the time window and the affected service or dimension.
2. Check whether a deployment happened recently: dashboard 1 → *Deployed revision per service*, or `az containerapp revision list -n <app> -g rg-smarthospital-dev -o table`.
3. Take a `correlation_id` from a failing request and follow it: [queries/03-follow-correlation-id.kql](queries/03-follow-correlation-id.kql).
4. Record the timeline (detected, diagnosed, mitigated, resolved) for the post-incident review ([template](drills/post-incident-review-template.md)).

Common mitigation commands:
```bash
RG=rg-smarthospital-dev
# roll back: send 100% of traffic to the previous healthy revision
az containerapp revision list -n <app> -g $RG -o table
az containerapp ingress traffic set -n <app> -g $RG --revision-weight <previous-revision>=100
# restart the active revision
az containerapp revision restart -n <app> -g $RG --revision <revision>
# scale up
az containerapp update -n <app> -g $RG --min-replicas 1 --max-replicas 5
```

---

## service-down
**Alert:** `alert-service-down-availability` (availability test fails from 2 locations) and `alert-service-down-no-healthy-replica` (repeated probe failures or crash loops). **Sev 1.**

- **Meaning:** The gateway health endpoint is unreachable from both test locations, or a container app has no healthy replica. Users cannot book, and clinical staff cannot work.
- **Confirm:** Dashboard 1 → *Availability tests*, *Replicas per service* and the failure-rate table. Open the Application Map (link on dashboard 1). Run `curl -i <gateway>/api/<service>/health`. Look at `ContainerAppSystemLogs_CL` for `ProbeFailed`/`BackOff` on the affected app. Check whether a deployment happened just before.
- **Mitigate:** Roll back to the previous revision if a deployment caused it. Otherwise restart the revision. If the cause is `CONFIG_ERROR` (`/ready` false), fix the Key Vault secret or the env var and create a new revision. If the cause is an APIM IP restriction, check the `ipSecurityRestrictions` of the app.
- **Escalate:** Service owner immediately; the platform owner if more than one service is down.
- **Queries:** [01-failure-rate-per-service](queries/01-failure-rate-per-service.kql), [03-follow-correlation-id](queries/03-follow-correlation-id.kql).

## high-failure-rate
**Alert:** `alert-high-failure-rate`. Failed requests > 5% for 5 min on any service (at least 10 requests in the bin). **Sev 2.**

- **Meaning:** One service returns errors (5xx or failed dependencies) for a large share of its requests.
- **Confirm:** Dashboard 1 failure-rate table, then dashboard 2 → *Error codes by operation* and *Outbound dependency failures*. Is it one operation or all of them? Is it a downstream dependency (`DEP_TIMEOUT`/`DEP_UNAVAILABLE`, an open circuit breaker) or the service itself (`DB_ERROR`)? Was there a recent deployment?
- **Mitigate:** Roll back the revision, restart it, or scale up. For a failing dependency, fix the dependency; the circuit breaker protects callers in the meantime. For `DB_ERROR`, see [database-pressure](#database-pressure).
- **Escalate:** Service owner.
- **Queries:** [01-failure-rate-per-service](queries/01-failure-rate-per-service.kql), [02-p95-by-operation](queries/02-p95-by-operation.kql).

## booking-latency
**Alert:** `alert-booking-latency`. p95 of `POST /v1/appointments` > 800 ms for 10 min (two 5-min bins). **Sev 3.**

- **Meaning:** Booking is slow. The SLO is 95% of bookings < 800 ms over 30 days.
- **Confirm:** Dashboard 2 → *Top slowest operations* and *DB query duration*. Look at the end-to-end transaction for a slow request: is the time in `db.query` spans, or in the Doctor and Staff slot fetch (HTTP dependency, 60 s cache)? Check PG CPU and connections.
- **Mitigate:** Remove the slow query or lock (drill 2). Scale `appointment-service` or `doctor-staff-service`. If PostgreSQL is saturated, see [database-pressure](#database-pressure).
- **Escalate:** Appointment service owner.
- **Queries:** [02-p95-by-operation](queries/02-p95-by-operation.kql), [07-slowest-endpoints-vs-slo](queries/07-slowest-endpoints-vs-slo.kql).

## dead-letter-messages
**Alert:** `alert-dead-letter-age` (metric: a subscription DLQ has been non-empty for 15 min) and `alert-dead-letter-burst` (log: > 5 dead-lettered in 10 min). **Sev 2.**

- **Meaning:** Events could not be processed (a poison message or a broken consumer). Downstream state (billing, EMR, notifications) is missing those facts until the messages are re-driven.
- **Confirm:** Dashboard 4 → *Dead-lettered events per consumer subscription*. Run [06-servicebus-dlq](queries/06-servicebus-dlq.kql) to see the consumer, the event type and the reason (`VALIDATION_ERROR` or another error code). Is it one bad message or every message of a type (a broken consumer)? Peek the DLQ in the portal (Service Bus Explorer) or through the service's `failed_work` rows.
- **Mitigate:** Fix the consumer (new revision) or the producer data. Then re-drive with `POST /v1/admin/failed-work/{id}/redrive`. This is safe because consumers are idempotent.
- **Escalate:** Owner of the consumer service.
- **Queries:** [06-servicebus-dlq](queries/06-servicebus-dlq.kql), [03-follow-correlation-id](queries/03-follow-correlation-id.kql).

## event-backlog
**Alert:** `alert-event-backlog`. The oldest message age (end-to-end latency `sh.events.latency_ms`, max) is > 2 min for `lab-events` / `emr-events` event types. **Sev 2.**

- **Meaning:** Consumers are falling behind on critical topics: lab results, lab orders, prescriptions. The 60-second lab-to-EMR SLO is at risk.
- **Confirm:** Dashboard 4 → *Publish vs consume*, *Oldest message age* and *Outbox backlog*. Check the consumer replicas (dashboard 1) and whether the consumer is up (drill 1: `lab-service` stopped). Check for slow DB queries in the consumer.
- **Mitigate:** Start the consumer or scale it out (`--min-replicas 1 --max-replicas 5`). Fix a slow query. If needed, pause noisy producers. Confirm that the backlog drains and that no events are lost (compare published and consumed counts).
- **Escalate:** Platform owner.
- **Queries:** [11-outbox-backlog-by-service](queries/11-outbox-backlog-by-service.kql), [06-servicebus-dlq](queries/06-servicebus-dlq.kql).

## critical-lab-alert-late
**Alert:** `alert-critical-lab-alert-late`. `sh.lab.critical_alerts{status=late}` > 0. **Sev 1, clinical safety.**

- **Meaning:** A critical lab value was not delivered to a doctor or acknowledged in time (SLO: 99% delivered within 1 min). A patient may be at risk.
- **Confirm:** Dashboard 3 → *Critical lab alerts by status* and the ack-time panel. Follow the trace Lab (`CriticalLabValueDetected` publish) → Notification (consume and send) → Lab Results agent using the alert's correlation id. Is notification-service down, is the provider failing, or is the doctor not acknowledging?
- **Mitigate:** **First, phone the ordering doctor or the ward directly.** Re-send the alert manually (the idempotency key `critical:<event_id>` prevents duplicates). Then fix the broken hop (restart notification-service, re-drive from the DLQ).
- **Escalate:** Clinical lead **and** the lab/notification service owner, immediately.
- **Queries:** [10-critical-alert-ack-time](queries/10-critical-alert-ack-time.kql), [03-follow-correlation-id](queries/03-follow-correlation-id.kql).

## container-instability
**Alert:** `alert-container-instability`. More than 3 restarts in 15 min for one app (RestartCount metric or system-log crash/back-off events). **Sev 2.**

- **Meaning:** A container is crash-looping: out of memory, a failing liveness probe, or a startup failure such as `CONFIG_ERROR`.
- **Confirm:** Dashboard 1 → *Container restarts* and *Memory*. Read the console logs: `az containerapp logs show -n <app> -g $RG --type console --tail 100`. Look for `CONFIG_ERROR` or out-of-memory errors.
- **Mitigate:** Roll back the revision. Fix missing config or secrets. Raise the memory or CPU allocation if it is out of memory.
- **Escalate:** Service owner.
- **Queries:** [01-failure-rate-per-service](queries/01-failure-rate-per-service.kql).

## database-pressure
**Alert:** `alert-database-pressure-cpu` (PG CPU > 85% for 10 min) and `alert-database-pressure-connections` (active connections > ~80% of max for 10 min). **Sev 3.**

- **Meaning:** The shared PostgreSQL Flexible Server (Burstable B1ms) is saturated. Every service may slow down.
- **Confirm:** Dashboard 2 → *DB query duration* and *PostgreSQL active connections*. Find the service with the slowest or most frequent `db.query` spans. In `pg_stat_activity`, look for long-running queries or locks.
- **Mitigate:** Kill long-running queries or locks. Reduce the connection pool sizes. Scale the server temporarily (`az postgres flexible-server update --sku-name Standard_B2s`; this costs more, so revert it afterwards).
- **Escalate:** Platform owner.
- **Queries:** [02-p95-by-operation](queries/02-p95-by-operation.kql), [07-slowest-endpoints-vs-slo](queries/07-slowest-endpoints-vs-slo.kql).

## llm-throttling
**Alert:** `alert-llm-throttling`. Azure OpenAI 429 rate > 10% (at least 10 calls). **Sev 3.**

- **Meaning:** Agents are being rate-limited by the Azure OpenAI deployment's TPM quota. Users get the friendly "AI unavailable" fallback.
- **Confirm:** Dashboard 5 → *LLM 429 rate* and *Model latency*, `sh.llm.errors` by code. Check the deployment capacity: `az cognitiveservices account deployment show`. Is one agent responsible for most of the tokens ([12-token-cost-per-agent-per-day](queries/12-token-cost-per-agent-per-day.kql))?
- **Mitigate:** Reduce agent parallelism or `MAX_TOKENS_PER_REQUEST`. Raise the deployment capacity (TPM) if the budget allows. Rule-based booking keeps working without the LLM.
- **Escalate:** Platform owner.
- **Queries:** [12-token-cost-per-agent-per-day](queries/12-token-cost-per-agent-per-day.kql), [04-agent-runs-blocks-approvals](queries/04-agent-runs-blocks-approvals.kql).

## guardrail-spike
**Alert:** `alert-guardrail-spike`. Guardrail blocks in the last hour > 3× the hourly baseline of the past day (and at least 5). **Sev 3.**

- **Meaning:** Something makes agents produce or attempt unsafe output or actions: a prompt-injection attempt, a bad prompt or model change, or a broken tool.
- **Confirm:** Dashboard 5 → *Guardrail blocks by rule*. Which agent and which rule? Did a deployment or a `CHAT_DEPLOYMENT` change happen? Do the blocks come from one user or role (dashboard 6)?
- **Mitigate:** Roll back the agent revision or the model configuration. Block the abusive user if it is an attack. Tighten the input filters.
- **Escalate:** AI engineering owner. Security contact if abuse is suspected.
- **Queries:** [04-agent-runs-blocks-approvals](queries/04-agent-runs-blocks-approvals.kql).

## suspicious-access
**Alert:** `alert-suspicious-access` (runs in the **audit workspace**). More than 10 forbidden responses in 5 min from one source or role, or restricted access outside 08:00–20:00 IST. **Sev 2.**

- **Meaning:** Possible credential misuse, enumeration or insider access to patient records.
- **Confirm:** Dashboard 6 → *403 by role and service*, *After-hours access* and *Unusual volume*. Find out who (subject or role), which records (patient_ref), when and from where. Check `sh.auth.failures` for forged or expired tokens (drill 4). Confirm that no data was returned (the responses were 401/403).
- **Mitigate:** Disable the account or let the token expire (30 min; rotate the signing key if it is compromised). Block the source IP in APIM. Review the audit trail.
- **Escalate:** Security contact. Follow the privacy-incident procedure if patient data was accessed.
- **Queries:** [05-forbidden-access-by-role](queries/05-forbidden-access-by-role.kql).

## token-or-cost-budget
**Alert:** `alert-token-budget` (daily `sh.llm.tokens` > `DAILY_TOKEN_BUDGET`) and the **Azure consumption budget** (80% / 100% of the monthly amount; defined in `infra/bicep/main.bicep`). **Sev 3.**

- **Meaning:** AI token spend or total Azure spend is above plan.
- **Confirm:** Dashboard 5 → *Tokens and estimated cost per agent per day*. Run [12-token-cost-per-agent-per-day](queries/12-token-cost-per-agent-per-day.kql). Check Cost Management → Cost analysis by resource (the usual drivers are Container Apps replicas, Log Analytics ingestion, PostgreSQL and AI Search).
- **Mitigate:** Lower `DAILY_TOKEN_BUDGET` / `MAX_TOKENS_PER_REQUEST`. Run `infra/scripts/stop-apps.sh` to scale all apps to 0. Lower the trace sampling (`OTEL_TRACES_SAMPLER_ARG`). After the demo, run `infra/scripts/teardown.sh`.
- **Escalate:** Project owner / budget holder.
- **Queries:** [12-token-cost-per-agent-per-day](queries/12-token-cost-per-agent-per-day.kql).
