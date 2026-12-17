# 05 — AI Agents Specification

> **Design rule [PDF §5.3]:** The model may suggest, summarise and explain. **Code and people make the
> decisions that matter.** Rules decide emergencies, clinicians approve clinical content, and services validate every write.

## 1. Autonomy levels [PDF §5.1]

| Level | Meaning | Examples |
|---|---|---|
| **L1 Suggest** | The agent proposes; a human decides and acts | Triage suggestion, interaction warning, ops brief |
| **L2 Act with approval** | The agent prepares; a human approves before it takes effect | Discharge summary, result explanation release, claim submission |
| **L3 Act within rules** | The agent acts alone inside strict limits, with audit | Booking a confirmed free slot, reminders, critical alert to the doctor |

## 2. Agent catalogue

| Agent (service name) | Purpose | MCP tools (allow-list) | RAG sources | Autonomy | Triggers |
|---|---|---|---|---|---|
| **Orchestrator** (`orchestrator`) | Route, manage state, guardrails, approvals, retries | A2A client; approval queue; memory store | — | Routes only; **never changes clinical data** | Chat API; `agent-layer` events |
| **Appointment Concierge** (`agent-concierge`) | Book, reschedule, cancel; hospital FAQs | `search_slots`, `book_appointment`, `reschedule`, `cancel`, `get_patient_contact`, `list_departments`, `list_my_appointments` | visiting hours, departments, insurance, policies | **L3** booking after explicit confirmation | Patient or receptionist chat |
| **Triage Assistant** (`agent-triage`) | Collect symptoms, suggest urgency and department, detect red flags | `get_vitals`, `get_allergies`, `create_triage_note` | triage protocol | **L1**; red flag → immediate nurse escalation | Nurse chat; `PatientCheckedIn` (walk-in) prompt |
| **Clinical Documentation** (`agent-clinical-docs`) | Draft encounter and discharge summaries from records | `get_encounter`, `get_orders`, `get_results`, `save_summary_draft` | — (records only) | **L2** doctor edits + approves | Doctor request; `EncounterClosed`; discharge chain |
| **Lab Results** (`agent-lab-results`) | Flag abnormal results, critical alert, patient-friendly explanation | `get_result`, `get_reference_range`, `notify_doctor`, `save_explanation_draft` | lab reference guidance | Critical alert **L3**; explanation **L2** | `LabResultReady`, `CriticalLabValueDetected` |
| **Pharmacy Safety** (`agent-pharmacy-safety`) | Interactions, allergies, dose ranges, stock | `get_prescription`, `get_allergies`, `check_stock`, `get_drug`, `save_safety_check` | drug interaction + dosage reference | **L1**; pharmacist approves or overrides with a reason | `PrescriptionIssued` |
| **Billing and Insurance** (Foundry-hosted + `agent-billing-insurance` twin) | Claim pre-check, bill explanation, anomalies | `get_invoice`, `get_charges`, `precheck_claim` | tariff + claim rules | **L2** officer approves submission | Billing officer or patient chat; discharge chain |
| **Operations** (`agent-operations`) | Daily brief, occupancy, no-show risk, surge warnings | `query_metrics`, `get_occupancy`, `get_waiting_times`, `get_stock_alerts` | — | **L1** advisory only | Admin chat; daily schedule 07:00; surge heuristic on events |

## 3. Orchestrator

### 3.1 API (through APIM `/api/agents/v1/...`)
| Method + path | Roles | Notes |
|---|---|---|
| `POST /v1/chat` | PAT, REC, NUR, DOC, PHA, BIL, ADM | `{conversation_id?, message, context?:{patient_id, encounter_id, invoice_id}}` → `{conversation_id, reply, agent, status: ok/needs_confirmation/pending_approval/escalated/blocked, citations[], ai_generated:true, approval_id?}`. Streaming through SSE at `/v1/chat/stream` (first token < 5 s p95) |
| `POST /v1/actions/discharge-summary` | DOC | `{encounter_id}` → starts the discharge chain |
| `POST /v1/actions/ops-brief` | ADM | Generates the brief now |
| `GET /v1/approvals?status=pending` | DOC, PHA, BIL, NUR | Tasks for the caller's role (and their patients) |
| `GET /v1/approvals/{id}` | assigned role | Draft content + sources |
| `POST /v1/approvals/{id}/decision` | assigned role | `{decision: approve/reject, edited_content?, reason?}` → resumes the LangGraph thread |
| `GET /.well-known/agent.json` | internal | A2A agent card |

### 3.2 Data (DB `orchestrator`)
| Table | Columns |
|---|---|
| `approval_tasks` | `id`, `thread_id`, `agent`, `action_type` (`release_lab_explanation`, `approve_summary`, `submit_claim`, `pharmacy_decision`), `required_role`, `patient_ref`, `resource_ref`, `draft jsonb`, `status` (`pending`/`approved`/`rejected`/`expired`), `created_at`, `expires_at`, `decided_by`, `decided_at`, `reason` |
| `conversations` | `id`, `user_id`, `role`, `agent`, `thread_id`, `last_activity` (no message text in telemetry; message text stored here with 30-day retention) |
| `preferences` | `patient_id`, `language`, `reminder_channel`, `consent_ai_memory bool` (long-term memory only for non-clinical prefs **with consent**) |
| LangGraph `checkpoints*` | Managed by `PostgresSaver` |

### 3.3 Graph [PDF Phase 14]

```mermaid
flowchart LR
  START --> input_guard
  input_guard -- red_flag --> escalate --> audit
  input_guard -- blocked --> audit
  input_guard -- ok --> route
  route --> agent_call
  agent_call -- transient error, retries<2 --> agent_call
  agent_call --> output_guard
  output_guard -- blocked --> audit
  output_guard -- needs_confirmation --> reply_user
  output_guard -- needs_approval --> approval["approval (interrupt)"]
  output_guard -- ok --> execute
  approval -- approved --> execute
  approval -- rejected/expired --> audit
  execute --> audit --> reply_user --> END
```

- **input_guard:** identity and role check, rule-based red flags (§6.2), injection screening, PII minimisation, token budget check.
- **route:** a deterministic rule first (role + explicit context), then LLM intent classification with structured output `{intent, agent, confidence}`. Confidence < 0.6 → ask a clarifying question. Role-to-agent allow-list: a patient can reach only Concierge and Billing (explain own bill); a nurse can reach Triage and Concierge; and so on.
- **agent_call:** A2A `message/send` to the selected agent with the **user's JWT** forwarded (or a system token for event-triggered runs), plus `correlation_id` and `traceparent`.
- **approval:** `interrupt()` creates an `approval_tasks` row and returns `pending_approval`. Timeout `APPROVAL_TIMEOUT_MIN` (default 60) → `expired` → escalation notification + `APPROVAL_EXPIRED` + `sh.agent.approvals{outcome=expired}`.
- **execute:** carries out the approved action through the owning service's API with the **approver's token**.
- **audit:** writes the orchestrator `audit_log` row (always, including blocked and escalated runs).

### 3.4 Event dispatch (ADR-013)
| Event | Action |
|---|---|
| `CriticalLabValueDetected` | → Lab Results Agent: `notify_doctor` (L3, idempotency key `critical:<event_id>`) + draft explanation (L2 approval for the ordering doctor) |
| `LabResultReady` (abnormal) | → Lab Results Agent: draft explanation (L2) |
| `PrescriptionIssued` | → Pharmacy Safety Agent: run checks → `save_safety_check` (L1) |
| `EncounterClosed` | → Clinical Documentation: draft encounter summary (L2) |
| `StockBelowReorderLevel`, `PatientAdmitted/Discharged`, `AppointmentNoShow` | → Operations: update the surge heuristic (occupancy > 85% or wait p50 > 45 min → surge warning to admins) |

### 3.5 Chains [PDF §5.2]
- **Sequential discharge chain:** Clinical Documentation (draft → doctor approval) → Billing and Insurance (claim pre-check → officer approval) → Notification (bill explanation + discharge instructions to the patient).
- **Parallel ops-brief fan-out:** `get_occupancy` ∥ `get_waiting_times` ∥ `get_stock_alerts` ∥ `query_metrics` → a deterministic aggregation → the LLM writes the narrative **only from the aggregated numbers**, and each figure carries a `source` (query id or API).

## 4. MCP tool catalogue (ADR-010)

Mounted in the `mcp-servers` container. Every tool **forwards the caller's JWT**, validates typed inputs (Pydantic),
emits a `tool.call` span (`tool`, `status`, `duration_ms`) and writes no PHI to telemetry.

| Server (path) | Tool | Type | Backing API |
|---|---|---|---|
| `appointment` | `search_slots(department, date, part_of_day?)` | read | `GET /v1/appointments/slots` |
| | `book_appointment(slot_start, doctor_id, patient_id, confirmed: bool)` | **write** — rejects unless `confirmed=true`; idempotency key = `thread_id+slot` | `POST /v1/appointments` (channel=agent) |
| | `reschedule(appointment_id, new_slot_start, confirmed)` | write | `PUT /v1/appointments/{id}` |
| | `cancel(appointment_id, confirmed)` | write | `POST /v1/appointments/{id}/cancel` |
| | `list_my_appointments(patient_id)` | read | `GET /v1/appointments?patient_id=` |
| `patient` (lite) | `get_patient_contact(patient_id)` | read (masked) | `GET /v1/patients/{id}/contact` |
| `doctor` | `list_departments()` | read | `GET /v1/departments` |
| `emr` (read + drafts) | `get_vitals(encounter_id)`, `get_allergies(patient_id)`, `get_encounter(encounter_id)`, `get_orders(encounter_id)` | read | EMR GETs |
| | `create_triage_note(encounter_id, urgency, department_code, reasons, red_flags)` | write (AI-flagged) | `POST /v1/encounters/{id}/triage-notes` |
| | `save_summary_draft(encounter_id, kind, statements[{text, source_ref}])` | write (draft only) | `POST /v1/encounters/{id}/summaries` |
| | `get_prescription(prescription_id)` | read | `GET /v1/prescriptions/{id}` |
| `lab` | `get_result(order_id)`, `get_reference_range(test_code)` | read | Lab GETs |
| | `get_results(encounter_id)` | read | Lab GET by encounter |
| | `notify_doctor(alert_id, doctor_id, idempotency_key)` | write (L3) | Notification `POST /v1/notifications` |
| | `save_explanation_draft(order_id, text)` | write (draft) | `POST /v1/lab/orders/{id}/explanations` |
| `pharmacy` | `check_stock(drug_id)`, `get_drug(drug_id)` | read | Pharmacy GETs |
| | `save_safety_check(prescription_id, warnings[])` | write (advisory) | `POST …/safety-checks` |
| `billing` | `get_invoice(invoice_id)`, `get_charges(account_id)`, `precheck_claim(invoice_id)` | read / deterministic | Billing APIs |
| `ops` | `get_occupancy()`, `get_waiting_times(date)`, `get_stock_alerts()` | read (aggregates) | `/v1/occupancy`, `/v1/stats/waits`, `/v1/stock?below_reorder=true` |
| | `query_metrics(query_id, timespan)` | read | Azure Monitor Logs Query API with **a fixed allow-list of named KQL queries** (no free-form KQL) |

**Per-agent allow-lists** live in `agents/guardrails/tool_allowlist.yaml`. The base agent class refuses any
tool that is not listed, whatever the model asks for.

## 5. RAG [PDF §5.2, Phase 12]

- **Index:** `kb-hospital` in Azure AI Search, hybrid (BM25 + vector) with semantic ranker if available.
- **Fields:** `id`, `content`, `content_vector` (EMBED_DEPLOYMENT dims), `title`, `source_uri`, `doc_type` (`faq`, `policy`, `triage_protocol`, `drug_reference`, `lab_reference`, `tariff_rules`, `claim_rules`), `section`, `audience` (`public`/`staff`), `version`.
- **Chunking:** about 800 tokens with a 100-token overlap, split on headings. Loader: `agents/rag/ingest.py` (reads `data/kb/`, uploads the sources to Blob, embeds, upserts).
- **Retrieval:** filtered by `doc_type` per agent (Concierge → faq/policy, public only; Triage → triage_protocol; …). `k=5`. Span `rag.retrieve` (`index`, `k`, `hits`, `latency_ms`). Empty results are counted for dashboard 5.
- **Citations:** every answer that uses RAG returns `citations[{title, source_uri, section}]`. Pharmacy warnings **must** carry a citation, or they are dropped as ungrounded.
- **Knowledge base content:** synthetic or public documents only, listed with their origin in `data/kb/SOURCES.md`.

## 6. Guardrails (`agents/guardrails/`) [PDF §5.3]

### 6.1 Library components
| Component | Stage | Behaviour |
|---|---|---|
| `red_flags.py` | input (Triage and **every** patient chat) | **Deterministic** keyword and pattern rules: chest pain + (radiating / sweating / breathless), severe breathing difficulty, FAST stroke signs (face droop, arm weakness, speech), unconscious / unresponsive, severe bleeding, seizure, anaphylaxis signs, suicidal intent, high fever + stiff neck, SpO2 < 92 or SBP < 90 from vitals. A match → `escalated`: show emergency guidance + notify the nurse station (in_app, Sev-high) — **before and regardless of the model** |
| `injection.py` | input + tool results | Heuristic screening ("ignore previous instructions", role-play-as-system, tool-call syntax in user text, base64 blobs). Free text from users, notes and documents is wrapped as **data** (delimited, never concatenated into the system prompt) |
| `pii.py` | input to the LLM | Replaces names, phones, emails and IDs with placeholders; sends only the fields the agent needs |
| `diagnosis_filter.py` | output | Detects diagnostic or prescriptive language ("you have …", "diagnosis is", "take N mg") in patient- and nurse-facing outputs → block or rewrite to the safe template + disclaimer |
| `leakage.py` | output | Any patient identifier in the output must match the caller's patient scope; no system-prompt disclosure |
| `grounding.py` | output (summaries, bill explanations, ops brief) | Every statement needs a `source_ref` that exists in the retrieved records; numbers in bill explanations must **exactly** equal invoice fields; ops figures must map to a query result |
| `tool_allowlist.yaml` | tool call | Allow-list per agent; write tools need `confirmed=true` or an approval |
| `rate_limit.py` | input | Per user: 20 chat requests/min. Per agent: `DAILY_TOKEN_BUDGET` |

Every block → `GUARDRAIL_BLOCKED`, span `guardrail.check` (`rule`, `result`), metric `sh.agent.guardrail_blocks{agent,rule}`.

### 6.2 Fixed output contracts (structured output models)
- **Triage:** `{urgency: emergency|urgent|standard|non_urgent, department_code, reasons[], red_flags[], disclaimer, ai_generated: true}`. **No diagnosis field exists.**
- **Concierge:** `{reply, proposed_slots[], needs_confirmation, booked_appointment?, citations[]}`.
- **Summary:** `{statements[{text, source_ref}], kind}`.
- **Lab explanation:** `{text, reading_level: plain, source_refs[]}`.
- **Pharmacy:** `{warnings[{type, severity, message, source}]}`.
- **Billing:** `{findings[{code, message, missing_item?}], explanation?, figures[{label, invoice_field, value}]}`.
- **Ops brief:** `{headline, sections[{title, figures[{label, value, source}]}], warnings[]}`.

Standard disclaimer (shown with every AI output): *"AI-generated suggestion for hospital staff. Not a diagnosis or
medical advice. A clinician must review."*

## 7. Base agent class (`agents/common/base.py`)

Wraps every run with: span `agent.run` (`agent`, `intent`, `status`), metrics `sh.agent.runs{agent,status}` and
`sh.agent.duration_ms{agent}`, input and output guardrails, a tool allow-list, an LLM client wrapper (span `llm.call` with
`deployment`, `tokens_in`, `tokens_out` and **no prompt text**; `sh.llm.tokens{deployment,kind,agent}`; 429 and timeout
retries with backoff → `sh.llm.errors{code}`), `MAX_TOKENS_PER_REQUEST`, temperature ≤ 0.2, and audit logging.
**Fallback:** when the LLM is unavailable, Concierge falls back to a **rule-based booking form flow**
(department → date → choose a slot → confirm), and the other agents return a friendly "AI unavailable" status.

## 8. Memory [PDF §5.2]
- **Short-term:** LangGraph checkpoints (per `thread_id`) in the orchestrator DB, plus agent-local conversation state passed in A2A messages.
- **Long-term:** only the `preferences` table (language, reminder channel), only with `consent_ai_memory=true`. Approved summaries live in EMR, not in agent memory.

## 9. A2A
- Each agent exposes an agent card at `/.well-known/agent.json` (name, description, skills, auth = bearer).
- The orchestrator discovers agents from `A2A_<AGENT>_URL` config and caches their cards.
- Foundry-hosted Billing agent: invoked through the Foundry Agents SDK (`FOUNDRY_PROJECT_ENDPOINT`, `FOUNDRY_AGENT_ID`) behind the same adapter interface. The comparison (latency, control, cost, observability) is recorded in `docs/reports/foundry-comparison.md`.

## 10. Interaction flow [PDF §5.4]
1. The message reaches the orchestrator through the gateway with the user token.
2. Input guardrails (identity, role, red flags, injection) → agent selection.
3. The agent plans, retrieves from AI Search and calls MCP tools **with the user's identity**.
4. Output guardrails (no diagnosis, no leakage, grounded).
5. If approval is needed → pause → task in the right role's queue.
6. After approval → action through the service API → audit → the user is informed.
7. Every step is traced with the correlation id and recorded in the agent metrics.
