# 07 — Monitoring and Observability Specification

Observability carries **22 of the 100 rubric marks**. Use the **exact names** below so that dashboards and queries work
the same everywhere.

## 1. Principles [PDF §7.1]
- **Three signals, one story:** metrics say *what*, traces say *where*, logs say *why*. All share `trace_id` + `correlation_id`.
- Instrument from the **first commit**.
- Technical **and** clinical-operations views.
- Events and AI are first-class signals (queue depth, DLQ, tokens, guardrail blocks, approval delays).
- Alert on user impact; **every alert has a runbook entry**.
- **No names, contact details, clinical text, lab values, prompts or completions in telemetry.**

## 2. Layers [PDF §7.2]

| Layer | What | Source |
|---|---|---|
| Platform | Replicas, restarts, CPU and memory, scale events, ingress status codes, image pull errors | Azure Monitor + Container Apps system logs |
| API and services | RED per service and operation; dependencies; exceptions | Application Insights (OTel auto-instrumentation) |
| Data stores | Query duration, connection pool, deadlocks, PG CPU and storage | Azure Monitor + custom metrics |
| Messaging | Active and DLQ counts, oldest message age, publish and consume rate, end-to-end latency | Service Bus metrics + `sh.events.*` |
| Agents and LLM | Runs, success, duration, tool calls, guardrail blocks, approvals, tokens, model latency, 429s | `sh.agent.*`, `sh.llm.*`, spans |
| Clinical ops | Bookings, no-shows, OPD wait, lab turnaround, critical alerts, prescriptions, stock, occupancy | Business metrics |
| Security and audit | Failed logins, 403s, unusual access, token errors | Logs + audit workspace |

## 3. Telemetry setup (`common.telemetry`)
- `setup_telemetry(service_name)` calls `configure_azure_monitor()` when `APPLICATIONINSIGHTS_CONNECTION_STRING` is set, and otherwise uses an OTLP exporter to the local collector. `OTEL_SERVICE_NAME` = the cloud role name.
- Auto-instrumentation: FastAPI, httpx, SQLAlchemy/asyncpg, logging. Service Bus spans are created manually (`event.publish`/`event.consume`).
- SQL statements are recorded **without parameter values** (`db.statement` sanitised; disable parameter capture).
- A span processor **drops or scrubs attributes** that match the PII denylist (`name`, `phone`, `email`, `address`, `dob`, `insurance`, `note`, `text`, `prompt`, `completion`, `value`) as a safety net.
- Sampling: 100% in dev and test; configurable `OTEL_TRACES_SAMPLER_ARG` in the cloud (start at 1.0 and lower if ingestion cost requires).

## 4. Custom metrics catalogue [PDF §7.3]

**Dimensions are low-cardinality only. Never patient ids or names.**

| Metric | Type | Dimensions | Emitted where |
|---|---|---|---|
| `sh.appointments.booked` | Counter | `channel` (agent, portal, reception), `department` | Appointment, on booking commit |
| `sh.appointments.noshow` | Counter | `department` | Appointment, no-show marking |
| `sh.opd.wait_ms` | Histogram | `department` | Appointment, consultation start (− check-in) |
| `sh.lab.turnaround_ms` | Histogram | `test_group` | Lab, result entry (− ordered_at) |
| `sh.lab.critical_alerts` | Counter | `status` (sent, acknowledged, late) | Lab (+ Notification on send) |
| `sh.prescriptions.issued` | Counter | — | EMR |
| `sh.pharmacy.stock_low` | Counter | `category` | Pharmacy |
| `sh.beds.occupancy_ratio` | Gauge | `ward` | Bed and Ward (observable gauge) |
| `sh.invoices.generated` | Counter | `type` (opd, ipd) | Billing |
| `sh.events.published` / `sh.events.consumed` | Counter | `event_type`, `service` | common outbox / consumer |
| `sh.events.dead_lettered` | Counter | `event_type`, `service` | common consumer / DLQ watcher |
| `sh.events.latency_ms` | Histogram | `event_type` | common consumer |
| `sh.outbox.pending` [D] | Gauge | `service` | common outbox |
| `sh.agent.runs` | Counter | `agent`, `status` (ok, failed, blocked) | Base agent |
| `sh.agent.duration_ms` | Histogram | `agent` | Base agent |
| `sh.agent.guardrail_blocks` | Counter | `agent`, `rule` | Guardrails |
| `sh.agent.approvals` | Counter | `agent`, `outcome` (approved, rejected, expired) | Orchestrator |
| `sh.agent.approval_wait_ms` | Histogram | `agent` | Orchestrator |
| `sh.llm.tokens` | Counter | `deployment`, `kind` (prompt, completion, embedding), `agent` | LLM wrapper |
| `sh.llm.errors` | Counter | `code` (429, timeout, filter) | LLM wrapper |
| `sh.auth.failures` | Counter | `reason`, `service` | Identity + `common.auth` |
| `sh.circuit_breaker.state_changes` [D] | Counter | `target`, `state` | `common.http` (dashboard 2) |
| `sh.rag.empty_results` [D] | Counter | `agent`, `index` | RAG retriever (dashboard 5) |

## 5. Structured log schema [PDF §7.4]

JSON, one object per line, UTC timestamps.

| Field | Required | Notes |
|---|---|---|
| `ts`, `level`, `service`, `event` | always | `event` is a dotted short name: `appointment.booked`, `access.denied`, `event.duplicate` |
| `trace_id`, `span_id`, `correlation_id` | always | Injected by the logging filter from the context |
| `patient_ref` | when applicable | HMAC (ADR-017) |
| `user_role` | when applicable | Role, never the username |
| `operation`, `duration_ms`, `status` | when applicable | |
| `error_code`, `exception` | on errors | From §9; exception messages must not include PII |
| `audit` | on restricted access | `true` → routed to the audit workspace |

```json
{"ts":"2026-12-17T09:14:22Z","level":"INFO","service":"appointment-service","event":"appointment.booked",
 "trace_id":"8f2c…e91","correlation_id":"c-8841","patient_ref":"p_7f3a91c2d4e5","user_role":"patient",
 "operation":"POST /v1/appointments","duration_ms":212,"status":201}
```
Rule: **log identifiers, never payloads.** Request and response bodies are never logged.

## 6. Distributed tracing [PDF §7.5]

`traceparent` propagates on **every HTTP, MCP and A2A call** and is **stored in every event envelope**.

| Span | Created by | Attributes |
|---|---|---|
| `gateway.request` | APIM (App Insights logger) | route, status, role |
| `http.server` (auto) | each service | route, status, duration |
| `db.query` (auto) | each service | statement type, duration (no values) |
| `event.publish` | outbox relay | `event_type`, `event_id` |
| `event.consume` | consumer | `event_type`, `event_id`, `delivery_count` |
| `agent.run` | orchestrator + agents | `agent`, `intent`, `status` |
| `guardrail.check` | orchestrator / base agent | `rule`, `result` |
| `rag.retrieve` | agents | `index`, `k`, `hits`, `latency_ms` |
| `llm.call` | agents | `deployment`, `tokens_in`, `tokens_out` (**no prompt text**) |
| `tool.call` | MCP servers / agents | `tool`, `status`, `duration_ms` |
| `approval.wait` | orchestrator | `agent`, `role`, `outcome`, `wait_ms` (span links resume → request) |

Correlation id: `x-correlation-id` header (APIM sets it if missing) → request context (contextvar) → logs, spans
(`correlation_id` attribute), outgoing headers, event envelopes, A2A metadata.

## 7. Dashboards [PDF §7.6]

Six Azure Workbooks, exported to `infra/monitoring/workbooks/*.json`. Each has **time-range and service parameters**.

| # | Dashboard | Audience | Required panels |
|---|---|---|---|
| 1 | Platform and Service Health | SRE | Replicas + restarts per service; CPU and memory; request rate, failure rate, p95 per service; availability tests; app map link; deployment revision; **SLO tiles** |
| 2 | API and Dependency Performance | Engineers | Top slow operations; error codes by operation; DB query duration and connections; Redis hit rate (N/A unless Redis is enabled); outbound dependency failures; circuit-breaker events |
| 3 | Clinical Operations | Admin | Bookings by channel; no-show rate; OPD wait by department; lab turnaround; critical alerts + ack time; occupancy by ward; stock alerts |
| 4 | Messaging and Workflow | Engineers, SRE | Active and DLQ per subscription; oldest message age; publish vs consume; end-to-end event latency; outbox backlog; admission saga progress; **SLO tiles** |
| 5 | Agents and LLM | AI engineers | Runs by agent/status; duration p50/p95; guardrail blocks by rule; approvals + wait; tokens + estimated cost per agent per day; model latency + 429 rate; RAG latency + empty-result rate |
| 6 | Security and Audit | Security (audit workspace RBAC) | Failed logins and token errors; 403 by role and service; restricted access by role; after-hours access; unusual volume; audit-event volume |

## 8. Alerts [PDF §7.7]

All alerts → action group `ag-smarthospital` (email + webhook). Defined in Bicep under `infra/monitoring/alerts/`.

| Alert | Condition | Sev | Type |
|---|---|---|---|
| Service down | Availability test fails from 2 locations, or no healthy replica | 1 | Availability + metric |
| High failure rate | Failed requests > 5% for 5 min on any service | 2 | Log (KQL) |
| Booking latency | p95 of `POST /v1/appointments` > 800 ms for 10 min | 3 | Log |
| Dead-letter messages | Any DLQ message older than 15 min, or > 5 in 10 min | 2 | Metric + log |
| Event backlog | Oldest message age > 2 min on `lab-events` / `emr-events` | 2 | Log (custom metric) |
| Critical lab alert late | `sh.lab.critical_alerts{status=late}` > 0 | 1 | Log/metric |
| Container instability | > 3 restarts in 15 min | 2 | Metric |
| Database pressure | PG CPU > 85% or connections > 80% for 10 min | 3 | Metric |
| LLM throttling | 429 rate > 10% for 10 min | 3 | Log |
| Guardrail spike | Blocks > 3× daily baseline | 3 | Log (dynamic threshold) |
| Suspicious access | > 10 forbidden in 5 min from one source or role, or restricted access outside 08:00–20:00 | 2 | Log (audit workspace) |
| Token or cost budget | Daily tokens > `DAILY_TOKEN_BUDGET`; Azure budget at 80% and 100% of monthly | 3 | Log + Consumption budget |

## 9. Error taxonomy [PDF §7.9]

Typed exceptions in `common.errors`. The code is recorded on the active span (`error.code`) and in logs. HTTP mapping is shown.

| Code | Cause | HTTP | Retry | Alert |
|---|---|---|---|---|
| `DEP_TIMEOUT` / `DEP_UNAVAILABLE` | Downstream slow or down; circuit open | 504 / 503 | Yes, backoff, CB | If sustained |
| `DB_ERROR` | Connection failure | 503 | Yes | If sustained |
| `DB_CONFLICT` | Concurrent booking, unique violation, version mismatch | 409 | No | If sustained |
| `EVENT_PUBLISH_FAILED` | Service Bus unavailable | — (async) | Yes, then failed | Yes |
| `EVENT_DEAD_LETTER` | Poison message | — | Then DLQ | Yes |
| `AUTH_INVALID` | Bad or expired token | 401 | No | On spike |
| `AUTH_FORBIDDEN` | Role or scope lacks permission | 403 | No | On spike |
| `VALIDATION_ERROR` | Invalid input | 422 | No | No |
| `NOT_FOUND` [D] | Unknown resource | 404 | No | No |
| `PATIENT_DUPLICATE` [D] | Duplicate registration | 409 | No | No |
| `STOCK_INSUFFICIENT` [D] | Dispense > stock | 409 | No | No |
| `LLM_RATE_LIMIT` / `LLM_TIMEOUT` | Azure OpenAI 429 or slow | 503 | Yes, backoff | If sustained |
| `GUARDRAIL_BLOCKED` | Safety rule stopped an output or action | 200 with `status=blocked` | No | On spike |
| `APPROVAL_EXPIRED` | No decision in time | — | Escalate | If sustained |
| `CONFIG_ERROR` | Missing config or secret (fail fast at startup; `/ready` false) | 500 | No | Yes (critical) |

The full catalogue with remediation is in `monitoring/error_catalogue.md`.

**Failed-work persistence:** dead-lettered events, failed notifications and expired approvals → `failed_work` + the re-drive endpoint.

**Cost controls:** Azure budget + alerts, `MAX_TOKENS_PER_REQUEST`, per-agent `DAILY_TOKEN_BUDGET`, cost on dashboard 5, weekly review of Log Analytics ingestion and sampling.

## 10. SLOs [PDF §7.8]

| SLI | Target | Window |
|---|---|---|
| Gateway availability (successful health checks) | 99.5% | 30 d |
| Booking requests < 800 ms | 95% | 30 d |
| Booking requests non-5xx | 99% | 30 d |
| Lab results in EMR within 60 s of entry | 95% | 7 d |
| Critical lab alerts delivered to a doctor within 1 min | 99% | 7 d |
| Events processed without dead-lettering | 99.9% | 7 d |
| Agent requests without system error | 97% | 7 d |
| Time to detect a simulated incident | ≤ 5 min | per drill |

## 11. Query pack (`monitoring/queries/*.kql`) [PDF §7.10]

Required: (1) failure rate per service, (2) p95 by operation, (3) follow one correlation id, (4) agent runs, blocks and approvals,
(5) forbidden access by role, (6) Service Bus DLQ. **Plus at least 5 of our own:** (7) slowest endpoints vs SLO, (8) admission saga progress by correlation id,
(9) approvals waiting > 15 min, (10) critical-alert ack time distribution, (11) outbox backlog by service, (12) token cost per agent per day,
(13) RAG empty-result rate. The table and column names must be verified in the Logs blade (`AppRequests`, `AppTraces`, `AppMetrics`, `AppDependencies`).

## 12. Runbook and incident drill [PDF §7.11]

`monitoring/runbook.md` has one entry per alert: **meaning → confirm → mitigate → escalate**. Minimum entries:

| Alert | Confirm | Mitigate | Escalate |
|---|---|---|---|
| Service down / failure rate | Failures view, app map, recent deployment? | Roll back the revision, restart, scale up | Service owner |
| Dead-letter | Inspect the message + error code: one bad message or a broken consumer? | Fix the consumer or data; re-drive | Service owner |
| Event backlog | Queue depth, consumer replicas, slow DB? | Scale consumers, fix the query, pause producers | Platform owner |
| Critical lab alert late | Trace Lab → Notification → agent | Re-send manually, phone the doctor, fix the hop | Clinical lead + owner |
| LLM throttling | `sh.llm.errors` by deployment, quota | Reduce parallelism, raise capacity, **rule-based booking fallback** | Platform owner |
| Suspicious access | Who, which role, which records, when | Disable the account or token, review the audit, inform security | Security contact |

### Drills (record detection, diagnosis and recovery times plus screenshots in `monitoring/drills/`)
| # | Fault | Expected signal | Recovery |
|---|---|---|---|
| 1 | Stop `lab-service` | Backlog + DLQ alerts, turnaround rises, EMR call failures | Start it; backlog drains; no lost events |
| 2 | Slow the appointment DB (long-running lock or query, or a lower SKU) | Booking p95 + DB pressure alerts; slow `db.query` spans | Remove the cause; compare before and after |
| 3 | Wrong `CHAT_DEPLOYMENT` for Concierge | Agent failures, `sh.llm.errors`, friendly fallback | Fix the setting, new revision |
| 4 | 20 requests with an expired or forged token | `sh.auth.failures`, 403s, suspicious-access alert, audit rows | Block the source; confirm no data returned |
| 5 | Malformed event published to a topic | Consumer error → DLQ → alert | Fix validation; re-drive valid messages |

Plus **one post-incident review**: timeline, root cause, what monitoring caught or missed, improvements.

## 13. Privacy of telemetry [PDF §7.12]
- Never record names, phones, addresses, insurance ids, free-text notes, lab values, or full prompts and responses.
- Keyed-hash `patient_ref` only.
- Audit events go to a separate access-controlled workspace. Operational retention is 30 days.
- SRE and engineers get **Monitoring Reader**; the audit dashboard is for security and compliance roles only.
- **CI check:** a unit test runs each service's happy path with a log capture and asserts that no seeded synthetic name, phone or note text appears. **T9** repeats this against the deployed telemetry.
