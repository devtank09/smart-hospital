# 00 — Architecture Decision Records

Format: **Context → Decision → Consequences**. Status: `Accepted` unless noted. When you change a
decision, add a new ADR that supersedes the old one; do not edit history.

---

## ADR-001 Backend language and framework — Accepted (user decision)
- **Context:** The PDF allows Python/FastAPI, Java or .NET [PDF §1.6]. The agent stack (LangChain, LangGraph, MCP SDK, A2A SDK) is Python-first.
- **Decision:** **Python 3.11 + FastAPI** for all 10 services, the MCP servers, the orchestrator and all agents. Pydantic v2, SQLAlchemy 2.x (async, `asyncpg`), Alembic.
- **Consequences:** One language, and one shared `common` package for every component.

## ADR-002 Infrastructure as Code — Accepted (user decision)
- **Decision:** **Bicep** modules under `infra/bicep/`, deployed with `az deployment group create`. Small imperative steps (for example seeding the AI Search index) are Azure CLI or Python scripts under `infra/scripts/`.
- **Consequences:** There is no state file. The whole environment must be recreatable in a new resource group (test T10).

## ADR-003 Front end — Accepted (user decision)
- **Decision:** **React + Vite + TypeScript** single-page app in `web/`, served by nginx in a container. It has role-based screens for patient chat and bookings, reception, doctor, nurse, lab, pharmacy, billing, admin operations brief and the approval queue. It calls only the API gateway.
- **Consequences:** The web app is the only external ingress apart from APIM. It is kept minimal: function over polish.

## ADR-004 Local message broker — Accepted (user decision)
- **Decision:** Local runs use the **official Azure Service Bus emulator** (Docker) with a config file that declares every topic and subscription from `04-events-spec.md`. The same `azure-servicebus` SDK is used locally and in the cloud. Only the connection string differs.
- **Consequences:** No broker abstraction layer is needed. The emulator needs SQL Edge/MSSQL as a sidecar container.

## ADR-005 Repository structure — Accepted
- **Decision:** A **monorepo** following [PDF Appendix A], with a **uv workspace**: `common/` is a workspace package and each service or agent is its own project with its own `pyproject.toml` and `uv.lock`, which pins dependencies.
- **Consequences:** Every service builds its own image. CI detects changed paths and builds only those images.

## ADR-006 Database layout — Accepted
- **Decision:** One Azure PostgreSQL Flexible Server with **one database per service** (`identity`, `patient`, `doctor_staff`, `appointment`, `emr`, `lab`, `pharmacy`, `billing`, `bed_ward`, `notification`, `orchestrator`). Each service has its own DB user that can reach only its own database. Locally, one `postgres:16` container uses the same per-database layout, created by an init script.
- **Consequences:** Cross-service joins are impossible by construction.

## ADR-007 Identity and tokens — Accepted
- **Decision:** A custom **Identity service** issues **RS256 JWTs** that last **30 minutes** (no refresh tokens: the user signs in again). Claims are `sub`, `role`, `patient_id` (patient role only), `staff_id` (staff roles), `iss`, `aud`, `exp`, `iat` and `jti`. The public keys are served at `/.well-known/jwks.json`. The signing key is in Key Vault in the cloud and in a git-ignored dev key file locally. APIM validates with `validate-jwt` against the JWKS, and every service validates again (defence in depth). Machine identities (agents and the orchestrator acting on events) get **client-credentials tokens** with `role=system` and an `agent` claim. Entra ID is a stretch goal [PDF §3.3].
- **Consequences:** `require_role(...)` in `common.auth` is the single enforcement point inside each service.

## ADR-008 Local API gateway — Accepted
- **Decision:** APIM has no local emulator. Locally, an **nginx** container does path routing (`/api/<service>/…`) and adds `x-correlation-id` when it is missing. JWT validation locally relies on the in-service checks.
- **Consequences:** APIM policies (rate limit, JWT, size limits) are tested only in the cloud. They are kept as code under `infra/apim/`.

## ADR-009 Topic design — Accepted
- **Decision:** There is **one Service Bus topic per producing service** (`patient-events`, `appointment-events`, `emr-events`, `lab-events`, `pharmacy-events`, `bed-events`, `billing-events`). Each consuming service has **one subscription per topic**, named after the consumer, with a **SQL filter on the `event_type` application property**. Settings: max delivery count 10, dead-lettering on expiry enabled, lock duration 60 s.
- **Consequences:** The full mapping is in `04-events-spec.md §4`. The emulator config is generated from that table.

## ADR-010 MCP server hosting — Accepted
- **Decision:** MCP servers are **thin adapters** in `agents/mcp_servers/`. They call the services' REST APIs and **forward the caller's JWT**, so every tool call is subject to the same role and patient-scope checks as a direct API call. All MCP servers run in **one container** (`mcp-servers`), mounted at separate paths (`/mcp/appointment`, `/mcp/patient`, …), using the streamable-HTTP transport of the official `mcp` Python SDK (`FastMCP`).
- **Consequences:** Agents never call databases. Tool permissions come from the forwarded token and the per-agent allow-list, never from the prompt. Running one container saves cost; the split is logical.

## ADR-011 Agent runtime and A2A — Accepted
- **Decision:** Each agent and the orchestrator is its own FastAPI service with an **A2A endpoint and agent card** (`/.well-known/agent.json`), built with the official `a2a-sdk` Python package. Agents use **LangChain** (model, prompts, tools, structured output) and **LangGraph** for multi-step flows. The orchestrator uses LangGraph with **`PostgresSaver`** checkpointing in the `orchestrator` database.
- **Consequences:** That makes 8 agent container apps. Agents run with `min-replicas 0` to save cost, except the orchestrator, which runs with `min-replicas 1`.

## ADR-012 Agent hosted in Foundry Agent Service — Accepted
- **Decision:** The **Billing and Insurance Agent** runs in **Foundry Agent Service**, with the billing MCP server attached as a tool. A self-hosted twin is kept for comparison [PDF Phase 14.4]. The Lab Results Agent stays self-hosted because it sits on the time-critical (L3) critical-alert path.
- **Consequences:** The orchestrator has a Foundry client adapter that sits behind the same A2A-like interface.

## ADR-013 Event-driven agent triggering — Accepted
- **Decision:** The agent layer has **one Service Bus subscriber, the orchestrator** (subscription `agent-layer` on the relevant topics). It dispatches events to agents over A2A. Agents do not subscribe to Service Bus themselves.
- **Consequences:** The agent layer has one event entry point, one trace continuation point and one place to apply guardrails.

## ADR-014 Critical lab alert delivery — Accepted
- **Decision:** Critical-value delivery must not depend on the LLM. The **Notification service** consumes `CriticalLabValueDetected` and sends the doctor alert deterministically. The Lab Results Agent's `notify_doctor` tool uses the **same idempotency key** (`critical:<event_id>`), so only one alert is ever sent and the agent adds context. The **Lab service** owns the alert record and its acknowledgement (`/v1/lab/critical-alerts/{id}/acknowledge`). It runs a checker that marks an alert `late` and emits `sh.lab.critical_alerts{status=late}`.
- **Consequences:** The 1-minute SLO holds even when Azure OpenAI is down.

## ADR-015 Approval queue ownership — Accepted
- **Decision:** The **orchestrator** owns the approval queue (table `approval_tasks`) and the LangGraph interrupts. Approved actions are carried out by calling the owning service's API with the **approver's token** (for example, a doctor releases a lab explanation through the Lab service).
- **Consequences:** The approval decision is audited in the orchestrator, and the effect is audited in the owning service.

## ADR-016 Audit store — Accepted
- **Decision:** Each service writes an **append-only `audit_log` table** in its own database. The service DB role has INSERT and SELECT only on that table, with no UPDATE or DELETE. Each audit record is also logged with `audit=true`. In Azure, a Data Collection Rule routes those records to a **separate Log Analytics workspace** (`law-smarthospital-audit`) with restricted RBAC.
- **Consequences:** The Security and Audit dashboard reads only the audit workspace.

## ADR-017 Patient pseudonymisation — Accepted
- **Decision:** `patient_ref = "p_" + hex(HMAC_SHA256(PATIENT_REF_HMAC_KEY, patient_id))[:12]`. It is computed by `common.privacy.patient_ref()`. Events carry `patient_id` (an opaque UUID) inside `data` for business processing and `patient_ref` in the envelope. **Telemetry only ever carries `patient_ref`.**
- **Consequences:** Support staff can follow a case without seeing identity. Rotating the key breaks correlation across the rotation, which is acceptable.

## ADR-018 Identifiers — Accepted
- **Decision:** Primary keys are UUIDv4. Human-facing codes, where useful, are separate columns: `MRN-000123` for patients, `A-1021` for appointments, `INV-…` for invoices.

## ADR-019 Slot ownership and booking consistency — Accepted
- **Decision:** **Doctor and Staff** owns slot *definitions* (availability, blocked flags). **Appointment** owns *bookings*. Double booking is prevented by a **partial unique index** on `appointments(doctor_id, slot_start) WHERE status IN ('booked','checked_in')`. A violation returns **409 `DB_CONFLICT`**. Appointment fetches slot definitions from Doctor and Staff over REST, with a timeout, a circuit breaker and a 60-second in-process cache. Doctor and Staff consumes appointment events only to show booked or free state on schedules.
- **Consequences:** Booking never depends on Notification, Billing or the agents. Doctor and Staff is on the critical booking path.

## ADR-020 Python tooling — Accepted
- **Decision:** `uv` for dependencies and the lockfile, `ruff` for lint and format, `mypy` in non-strict mode, `pytest` + `pytest-asyncio` + `httpx`, and `testcontainers` for integration tests. `schemathesis` is optional for API fuzzing.

## ADR-021 Models — Accepted (configurable)
- **Decision:** Azure OpenAI has one **chat deployment** and one **embedding deployment**, named in config (`CHAT_DEPLOYMENT`, `EMBED_DEPLOYMENT`). Model versions are not hardcoded. Defaults: a small, fast GPT-4-class chat model, temperature ≤ 0.2, and `text-embedding-3-small`. Structured output is used for every agent response.

## ADR-022 Blob storage — Accepted
- **Decision:** Invoice PDFs and knowledge-base source documents go in Azure Blob Storage (Azurite locally). Invoice PDFs are generated with `reportlab`.

## ADR-023 Scheduling inside services — Accepted
- **Decision:** Time-based work (reminders, critical-alert lateness checks, daily bed charges, approval expiry, the outbox relay) runs as **in-process async loops** that poll the service's own DB with `SELECT … FOR UPDATE SKIP LOCKED`, so they are safe with multiple replicas. There is no external scheduler.
