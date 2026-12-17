# Error Catalogue

Typed exceptions live in `common.errors` ([docs/07 §9](../docs/07-observability-spec.md)). The code is recorded on the
active span (`error.code`) and in the log line (`error_code`). It is returned in the error envelope as well.
Messages never contain PII.

| Code | Cause | HTTP | Retry | Alert | Remediation |
|---|---|---|---|---|---|
| `DEP_TIMEOUT` | A downstream service did not answer within the timeout | 504 | Yes: exponential backoff, then circuit breaker | If sustained → [high-failure-rate](runbook.md#high-failure-rate) | Check the dependency's health and latency (dashboard 2, *Outbound dependency failures*). Scale or fix the slow dependency. Tune the timeout only if the SLO allows it. |
| `DEP_UNAVAILABLE` | Downstream down, connection refused, or circuit open | 503 | Yes: backoff; the circuit breaker short-circuits while open | If sustained → [service-down](runbook.md#service-down) | Restore the downstream service (restart or roll back). The circuit closes automatically after the half-open probe succeeds. |
| `DB_ERROR` | Database connection failure or pool exhausted | 503 | Yes (transient) | If sustained → [database-pressure](runbook.md#database-pressure) | Check PG availability, CPU and connections. Reduce pool sizes. Check the `DATABASE_URL` secret. |
| `DB_CONFLICT` | Concurrent booking (partial unique index), unique violation, optimistic version mismatch | 409 | No (the client re-reads and retries a different action) | If sustained (abnormal conflict rate) | Usually expected (a double-booking attempt). A spike suggests a client retry loop or a slot-cache bug. Check the appointment logs. |
| `EVENT_PUBLISH_FAILED` | Service Bus unavailable or rejected the send; the outbox row reached 10 attempts | — (async) | Yes: outbox backoff, then `failed` + `failed_work` row | Yes → [event-backlog](runbook.md#event-backlog) | Check the Service Bus namespace health and the managed identity role (Data Sender). After recovery, re-drive the `failed_work` rows. |
| `EVENT_DEAD_LETTER` | Poison message (schema-invalid) or a consumer error after max delivery (10) | — | Then DLQ | Yes → [dead-letter-messages](runbook.md#dead-letter-messages) | Inspect the DLQ reason. Fix the consumer or producer. Re-drive with `POST /v1/admin/failed-work/{id}/redrive`. |
| `AUTH_INVALID` | Missing, malformed, expired or forged JWT (bad signature, issuer or audience) | 401 | No | On spike → [suspicious-access](runbook.md#suspicious-access) | The client signs in again. For a spike, check `sh.auth.failures` by reason and the source. Confirm that the JWKS URL and `JWT_ISSUER`/`JWT_AUDIENCE` are correct. |
| `AUTH_FORBIDDEN` | Role or patient scope lacks permission (deny by default); audited | 403 | No | On spike → [suspicious-access](runbook.md#suspicious-access) | Expected for a wrong role. A spike means probing or misconfigured roles: review the audit workspace (dashboard 6). |
| `VALIDATION_ERROR` | Invalid input (Pydantic `extra="forbid"`, upload type or size), or invalid event envelope | 422 | No | No | Fix the client request. For events, the message is dead-lettered with this reason: fix the producer. |
| `NOT_FOUND` | Unknown resource id | 404 | No | No | Check the id. A pattern of 404s on patient ids may indicate enumeration: check dashboard 6. |
| `PATIENT_DUPLICATE` | Registration matches an existing patient (identity keys) | 409 | No | No | Use the existing MRN. Reception merges records if they really are duplicates. |
| `STOCK_INSUFFICIENT` | Dispense quantity is more than the stock on hand | 409 | No | No | Restock or partially dispense. `StockBelowReorderLevel` should already have been raised. |
| `LLM_RATE_LIMIT` | Azure OpenAI returned 429 (TPM quota) | 503 | Yes: backoff with retry-after, then friendly fallback | If sustained → [llm-throttling](runbook.md#llm-throttling) | Reduce parallelism or tokens per request. Raise the deployment capacity. Rule-based flows continue. |
| `LLM_TIMEOUT` | Azure OpenAI call exceeded its timeout | 503 | Yes: backoff | If sustained → [llm-throttling](runbook.md#llm-throttling) | Check model latency (dashboard 5) and the Azure OpenAI service health. Shorten prompts or `MAX_TOKENS_PER_REQUEST`. |
| `GUARDRAIL_BLOCKED` | A safety rule stopped an agent output or action | 200 with `status=blocked` | No | On spike → [guardrail-spike](runbook.md#guardrail-spike) | Expected occasionally. For a spike, see which rule and agent. Check for prompt injection or a bad model or prompt change. |
| `APPROVAL_EXPIRED` | A human-approval task had no decision within `APPROVAL_TIMEOUT_MIN` | — | Escalate (re-queue to the role lead) | If sustained ([09-approvals-waiting-over-15min](queries/09-approvals-waiting-over-15min.kql)) | Clear the approval queue. Check staffing for the approver role. The expired task goes to `failed_work` and can be re-raised. |
| `CONFIG_ERROR` | Missing or invalid config or secret at startup (fail fast; `/ready` returns false) | 500 | No | Yes (critical) → [container-instability](runbook.md#container-instability) / [service-down](runbook.md#service-down) | Fix the env var or Key Vault secret (check that the managed identity has Key Vault Secrets User). Create a new revision. |

## Failed-work persistence
Dead-lettered events, failed notifications and expired approvals create a `failed_work` row in the owning service's
database. Re-drive them with `POST /v1/admin/failed-work/{id}/redrive` (admin role). Re-drive re-publishes the
event with the same `event_id`, which is safe because every consumer is idempotent.
