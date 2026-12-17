# Smart Hospital Platform — Source of Truth

These documents are the single source of truth for design and implementation. They are derived from
`smart_hospital_project_description.pdf` (v1.0, 17 Dec 2026). The tag `[PDF §x.y]` marks content
taken directly from the brief. The tag `[DERIVED]` marks detail we added to make the brief
implementable. Every derived *decision* is recorded as an ADR in `00-decisions.md`.

| # | Document | Contents |
|---|----------|----------|
| 00 | [decisions.md](00-decisions.md) | Architecture Decision Records (tech stack and design choices) |
| 01 | [requirements.md](01-requirements.md) | Scope, personas, functional stories (PAT/DOC/APP/…), agent stories (AG-x), NFRs, success criteria |
| 02 | [architecture.md](02-architecture.md) | Logical and deployment architecture, principles, communication patterns, repo layout |
| 03 | [services-spec.md](03-services-spec.md) | One section per microservice: data model, REST API, events, business rules |
| 04 | [events-spec.md](04-events-spec.md) | Envelope, event catalogue with schemas, topics and subscriptions, outbox, idempotency, sagas |
| 05 | [agents-spec.md](05-agents-spec.md) | Orchestrator and 7 agents, MCP tool catalogue, A2A, RAG, memory, guardrails, approvals |
| 06 | [security-spec.md](06-security-spec.md) | Data classification, RBAC matrix, JWT, audit, network, secrets |
| 07 | [observability-spec.md](07-observability-spec.md) | Metrics, logs, spans, dashboards, alerts, SLOs, error taxonomy, runbook, drills |
| 08 | [conventions.md](08-conventions.md) | Coding and API conventions, error format, configuration keys, Definition of Done |
| 09 | [testing-spec.md](09-testing-spec.md) | Test levels, acceptance tests T1–T10, agent evaluation sets |
| 10 | [implementation-plan.md](10-implementation-plan.md) | Phases 1–18 with checkpoints, status tracker, traceability matrix |

## How to use these docs

- **Before coding:** read the relevant spec. Requirement IDs (e.g. `APP-1`, `AG-2`, `T1`) must be referenced
  in PR descriptions and in test names/docstrings.
- **When a spec is wrong or incomplete:** change the spec in the same PR as the code. A design change
  needs a new ADR.
- **Status:** `10-implementation-plan.md` tracks which phase and checkpoint we have reached.
