# CLAUDE.md — Smart Hospital Platform

This repository implements the **Smart Hospital Platform** (Milestone 3 capstone, Beulix Solutions).
The original brief is `smart_hospital_project_description.pdf`. The files in `docs/` are the
**source of truth** distilled from it, plus the decisions we made on top of it.

## Before writing any code

1. Read `docs/README.md` (index) and the spec(s) relevant to the task.
2. If the task touches a service, read its section in `docs/03-services-spec.md` **and** the events it
   produces/consumes in `docs/04-events-spec.md`.
3. If the task touches an agent, read `docs/05-agents-spec.md` and the guardrails section.
4. Every change must satisfy `docs/08-conventions.md` (Definition of Done).
5. If the code you are about to write contradicts a spec, **stop and ask** — or update the spec first
   (with an ADR in `docs/00-decisions.md` if it is a design decision). Specs and code must never drift.

## Non-negotiable rules (summary — details in docs)

- **Database per service.** No service reads another service's tables. Cross-service data = REST or events.
- **Events for facts, APIs for questions.** Events are published only through the **outbox**; consumers are **idempotent**.
- **No PII/PHI in telemetry.** Logs, spans, metric dimensions carry `patient_ref` (HMAC), never names,
  phone, address, insurance id, note text, lab values, prompts or completions.
- **Humans decide on clinical matters.** Prescriptions, result release to patients, clinical summaries and
  claim submissions require human approval. Emergency red flags are detected by **rules**, not the LLM.
- **Deny by default.** Every endpoint declares its roles; services enforce role + patient scope (not only the gateway).
- **Audit** every read/write of restricted (PHI) data.
- **Secrets** never in code, images, git, or logs. Use Key Vault + managed identity (cloud) / `.env` not committed (local).
- **Synthetic data only.**
- Use the exact metric names, span names, log fields, and error codes in `docs/07-observability-spec.md`.

## Stack (see ADRs)

Python 3.11 · FastAPI · Pydantic v2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 · Azure Service Bus
(emulator locally) · OpenTelemetry → Application Insights · LangChain / LangGraph · MCP (official Python SDK)
· A2A · Azure OpenAI · Azure AI Search · Foundry Agent Service · React + Vite + TypeScript ·
Docker / Azure Container Apps · Azure API Management · Bicep · GitHub Actions · pytest · k6 · uv.

## Commands (fill in as they are created)

- Local platform: `docker compose up -d`
- Tests for a service: `uv run pytest services/<name>`
- New service from template: `python scripts/create_service.py <name>`
