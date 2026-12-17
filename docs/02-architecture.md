# 02 — Architecture

## 1. Overview [PDF §3.1]

Clients reach the platform through an **API gateway** (Azure API Management) that validates JWTs issued
by the **Identity service**. Business capabilities are **independent microservices** on Azure Container Apps,
each with **its own database**. Services use **REST** for immediate answers and **Service Bus events**
for everything asynchronous. An **agent layer** sits beside the services: agents use the services'
capabilities as **MCP tools**, collaborate over **A2A**, retrieve guidance from **Azure AI Search** (RAG)
and reason with **Azure OpenAI**. Every layer emits telemetry to **Azure Monitor**.

```mermaid
flowchart TB
  subgraph Clients
    WEB[React web app<br/>patient · staff · admin · approvals]
  end
  WEB --> APIM[API Gateway<br/>Azure API Management<br/>JWT · rate limit · correlation id]
  APIM --> IAM[Identity & Access svc]

  subgraph AgentLayer[AI agent layer - internal ingress]
    ORCH[Orchestrator<br/>LangGraph · approvals · guardrails]
    CON[Concierge]:::ag
    TRI[Triage]:::ag
    DOCA[Clinical Docs]:::ag
    LABA[Lab Results]:::ag
    PHA[Pharmacy Safety]:::ag
    BILA[Billing & Insurance<br/>Foundry-hosted]:::ag
    OPS[Operations]:::ag
    MCP[MCP servers<br/>thin adapters, forward user JWT]
  end
  APIM --> ORCH
  ORCH -- A2A --> CON & TRI & DOCA & LABA & PHA & BILA & OPS
  CON & TRI & DOCA & LABA & PHA & BILA & OPS -- MCP --> MCP

  subgraph Services[Microservices - internal ingress, DB per service]
    PAT[Patient]
    DOC[Doctor & Staff]
    APP[Appointment]
    EMR[Clinical Records EMR]
    LAB[Lab]
    PHR[Pharmacy & Inventory]
    BIL[Billing & Insurance]
    BED[Bed & Ward]
    NOT[Notification]
  end
  APIM --> Services
  MCP -- REST --> Services

  Services <-- outbox / subscriptions --> SB[(Azure Service Bus<br/>topics per producer)]
  ORCH <-- agent-layer subscription --> SB

  Services --> PG[(PostgreSQL Flexible Server<br/>one database per service)]
  BIL & AgentLayer --> BLOB[(Blob Storage)]
  AgentLayer --> AOAI[Azure OpenAI] & SRCH[Azure AI Search]
  ORCH --> PG

  Services & AgentLayer & APIM -.telemetry.-> MON[Application Insights · Log Analytics<br/>Workbooks · Alerts · Action group]
  classDef ag fill:#efe6ff,stroke:#7b5cc4
```

## 2. Principles [PDF §3.2]

1. **Database per service.** A service's data is private; others use its API or events.
2. **Events for facts, APIs for questions.**
3. **Design for failure.** Every remote call has a timeout, a retry policy and a fallback; consumers are idempotent.
4. **Humans decide on clinical matters.** Agents suggest and draft; clinicians approve.
5. **Observability is a feature.** Health checks, traces, metrics and structured logs ship from the first commit.
6. **Least privilege everywhere.** Managed identities, RBAC, internal ingress.
7. **Code and people make the decisions that matter** [PDF §5.3]. Rules decide emergencies, clinicians approve clinical content, and services validate every write.

## 3. Technology stack [PDF §3.3 + ADRs]

| Layer | Technology |
|---|---|
| Services | Python 3.11, FastAPI, Pydantic v2, SQLAlchemy 2 async + asyncpg, Alembic |
| Gateway | Azure API Management (Consumption or Developer); nginx locally (ADR-008) |
| Identity | Custom Identity service, RS256 JWT + JWKS (ADR-007); Entra ID as a stretch goal |
| Data | Azure PostgreSQL Flexible Server 16 (DB per service), Blob Storage (Azurite locally), Redis optional/deferred |
| Messaging | Azure Service Bus Standard (topics and subscriptions); Service Bus emulator locally (ADR-004) |
| AI | Azure OpenAI (chat + embedding), Azure AI Search, Foundry Agent Service |
| Agent frameworks | LangChain, LangGraph, MCP Python SDK (`FastMCP`), `a2a-sdk`; Microsoft Agent Framework optional |
| Front end | React + Vite + TypeScript, nginx container |
| Hosting | Docker, Azure Container Registry, Azure Container Apps |
| Secrets | Key Vault + user-assigned managed identities |
| Observability | OpenTelemetry (`azure-monitor-opentelemetry` distro), Application Insights, Log Analytics, Workbooks, Azure Monitor alerts |
| DevOps | GitHub, GitHub Actions (OIDC to Azure), Bicep, pytest, k6, uv, ruff, Trivy (image scan) |

## 4. Communication patterns [PDF §3.4]

| Pattern | When | Example |
|---|---|---|
| Sync REST through the gateway | The user waits for the answer | Search slots; book |
| Internal service-to-service REST | A service needs an immediate answer | Appointment → Doctor and Staff (slot definitions) |
| Async publish/subscribe | Something happened and others may react | `LabResultReady` → EMR, Notification, agents |
| Outbox | Reliable publish after a DB change | Appointment row + outbox row in one transaction |
| Saga (choreography) | A process spans services | Admission → discharge → invoice |
| MCP tool call | An agent reads or changes data through a governed interface | Concierge → `book_appointment` |
| A2A task | Agent-to-agent delegation | Orchestrator → Lab Results Agent |

### Internal REST call rules [DERIVED]
- All calls go through `common.http.ServiceClient`. It has a **2 s connect / 5 s read timeout** by default, **3 retries with exponential backoff and jitter** for idempotent methods only (GET/PUT/DELETE, or POST with an `Idempotency-Key`), and a **circuit breaker** that opens after 5 consecutive failures for 30 s and then goes half-open.
- The client propagates `traceparent`, `x-correlation-id` and `Authorization`: the user token, or a system token when the call is event-triggered.
- Internal service URLs are `http://<app-name>` (Container Apps internal DNS) or the docker-compose service names locally.

## 5. Critical vs non-critical services [DERIVED, NFR availability]

| Booking critical path | Non-critical for booking (may fail without stopping booking) |
|---|---|
| APIM, Identity, Appointment, Doctor and Staff, Patient (lookup), PostgreSQL | Notification, EMR, Lab, Pharmacy, Billing, Bed and Ward, all agents, Service Bus (outbox buffers events) |

Booking writes its event to the outbox. If Service Bus is down, the relay retries later and booking still succeeds.

## 6. Deployment topology (Azure) [PDF Phase 2, 10]

| Resource | Name (dev) | Notes |
|---|---|---|
| Resource group | `rg-smarthospital-dev` | Region `centralindia` (configurable) |
| Container Apps env | `cae-smarthospital` | Linked to Log Analytics |
| Container Apps | `identity-service`, `patient-service`, `doctor-staff-service`, `appointment-service`, `emr-service`, `lab-service`, `pharmacy-service`, `billing-service`, `bed-ward-service`, `notification-service`, `mcp-servers`, `orchestrator`, `agent-concierge`, `agent-triage`, `agent-clinical-docs`, `agent-lab-results`, `agent-pharmacy-safety`, `agent-billing-insurance` (self-hosted twin), `agent-operations`, `web` | All **internal ingress** except `web`. APIM reaches services through the environment's internal endpoint (a VNet-integrated environment, or external ingress restricted to APIM IPs as the fallback; see the note below) |
| ACR | `acrsmarthosp<suffix>` | Images tagged with the git SHA |
| PostgreSQL | `pg-smarthosp<suffix>` | Burstable B1ms; 11 databases |
| Service Bus | `sb-smarthosp<suffix>` | Standard tier (topics) |
| Key Vault | `kv-smarthosp<suffix>` | RBAC mode |
| Storage | `stsmarthosp<suffix>` | Containers `invoices`, `kb-sources` |
| APIM | `apim-smarthosp<suffix>` | One API per service + `agents` API |
| Azure OpenAI | `aoai-smarthosp<suffix>` | Chat + embedding deployments |
| AI Search | `srch-smarthosp<suffix>` | Index `kb-hospital` |
| Foundry project | `fdy-smarthosp` | Hosts the Billing and Insurance agent |
| App Insights | `appi-smarthospital` | Workspace-based |
| Log Analytics | `law-smarthospital`, `law-smarthospital-audit` | Operational (30-day retention) and audit (restricted) |
| Managed identities | `id-<service>` per app | Least-privilege roles (AcrPull, Key Vault Secrets User, SB Data Sender/Receiver, Blob Data Contributor, Cognitive Services OpenAI User, Search Index Data Reader) |
| Action group | `ag-smarthospital` | Email + webhook |

> **APIM ↔ internal ingress note:** APIM Consumption tier cannot join a VNet. Option A is the APIM
> Developer tier with VNet injection into the Container Apps environment VNet. Option B, the
> budget fallback, gives services external ingress with **IP restrictions that allow only APIM's
> outbound IPs**, plus in-service JWT validation. Record which option is used in ADR-024 when Phase 2 starts.

## 7. Local topology (docker-compose)

`postgres:16` (init script creates 11 DBs + users) · Service Bus emulator + its MSSQL sidecar · Azurite ·
`otel/opentelemetry-collector-contrib` (forwards to App Insights when `APPLICATIONINSIGHTS_CONNECTION_STRING`
is set; otherwise to a local Jaeger + Prometheus for viewing) · nginx gateway · all services, agents,
`mcp-servers`, `web`.
Agents locally need real Azure OpenAI and AI Search endpoints (no emulator). When these are not configured,
agents return a friendly "AI unavailable" message and the rule-based flows still work.

## 8. Repository layout [PDF Appendix A + ADR-005]

```
smart-hospital/
  CLAUDE.md  README.md  docker-compose.yml  pyproject.toml (uv workspace)  .env.example
  docs/                         # source of truth (this folder)
  infra/
    bicep/                      # main.bicep + modules/
    apim/                       # API definitions and policies
    scripts/                    # deploy.sh, seed-search.py, …
    monitoring/                 # workbook templates (6), alert rules, action group
    servicebus-emulator/config.json
  common/                       # shared package: config, logging, telemetry, auth, errors,
                                # http client (retry/CB), outbox, consumer, privacy, audit
  services/
    identity/ patient/ doctor_staff/ appointment/ emr/
    lab/ pharmacy/ billing/ bed_ward/ notification/
    (each: app/, tests/, migrations/, Dockerfile, README.md, openapi.json, pyproject.toml)
  events/                       # JSON Schemas per event + examples
  agents/
    common/                     # base agent class, LLM client, telemetry, structured outputs
    orchestrator/ concierge/ triage/ clinical_docs/
    lab_results/ pharmacy_safety/ billing_insurance/ operations/
    guardrails/ mcp_servers/ rag/ evaluation/
  monitoring/
    queries/  runbook.md  error_catalogue.md  alerts/  drills/
  data/                         # synthetic data generator (Faker, fixed seed), KB sources
  web/                          # React + Vite app
  tests/                        # e2e/, load/ (k6), security/, contract/
  scripts/                      # create_service.py, run_scenarios.py
  .github/workflows/
```
