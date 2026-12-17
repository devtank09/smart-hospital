# 10 — Implementation Plan, Status and Traceability

Work phase by phase. **Do not start a phase until the previous checkpoint passes** [PDF §9]. Update the status
column in the same PR that completes the work.

Detailed snapshot: see [PROGRESS.md](PROGRESS.md).

Status legend: ⬜ not started · 🟨 in progress · ✅ checkpoint passed · ⏭ deferred

## 1. Phases [PDF §9, §11]

| Stage | Phase | Goal | Checkpoint | Status |
|---|---|---|---|---|
| 1 Plan & foundation | **P1** Plan, team, repo | Backlog, monorepo (uv workspace), DoD, synthetic data plan | Repo created; ownership table in the README; `data/generate.py` runs | ✅ |
| | **P2** Azure foundation | Bicep: RG, ACR, LAW ×2, App Insights, CAE, PG, SB, Storage, KV, APIM, AOAI, AI Search, MIs + roles | All resources exist; SB topic send/receive works; the model answers a test prompt | 🟨 |
| | **P3** Service template + `common` | `common/` modules (08 §4); template; correlation middleware; `scripts/create_service.py` | A new service from the template runs locally, passes its tests, exposes health, writes JSON logs with a correlation id | ✅ |
| 2 Core platform | **P4** Identity + gateway | Identity svc, seed users, `require_role`, APIM APIs and policies, nginx locally | Sign in → protected API through the gateway; 401 without a token, 403 with the wrong role, both logged (T11) | 🟨 |
| | **P5** Patient, Doctor & Staff, Appointment | Registration + duplicates, slots, booking/reschedule/cancel/check-in/waitlist, outbox | Register → slots → book through the gateway → event in the topic; **T1 passes** | ✅ |
| | **P6** EMR, Lab, Pharmacy | Encounters, notes history, orders, results + flags + critical, verification + dispense + stock, audit | Consultation → lab + prescription events processed; critical event raised; audit rows exist | ✅ |
| | **P7** Billing, Bed & Ward, Notification | Charges from events, invoices + PDF, claim pre-check + mock insurer; admissions; reminders + retry | Admission→discharge yields a correct invoice (T18); reminders sent once | ✅ |
| 3 Integration & deploy | **P8** Event-driven integration | All topics and subscriptions (04 §4), DLQ policy, consumer base, saga + compensation | Consultation flow works end to end through events; T3, T5, T13 pass; one trace spans producer→queue→consumer (T20) | 🟨 |
| | **P9** Containerise + run locally | Dockerfiles, docker-compose (PG, SB emulator, Azurite, OTel collector, nginx), contract tests | `docker compose up` works; scripted scenarios (no agents) pass; contract tests green | 🟨 |
| | **P10** Deploy to Azure + CI/CD | Container Apps (internal ingress, MI, KV secrets, probes, scale rules), GitHub Actions OIDC, revisions, migrations job | Push to main deploys changed services; scenarios (no agents) pass on Azure through APIM | 🟨 |
| 4 Observability | **P11** Instrumentation | `setup_telemetry` everywhere, custom spans + all `sh.*` metrics, JSON logs, audit sink, availability tests | One booking = one end-to-end trace; custom metrics visible; **no PII** in telemetry | 🟨 |
| 5 Agents | **P12** Agent foundations | MCP servers, RAG ingest + index, guardrail library, memory, base agent | Every MCP tool works with the correct identity; RAG cites passages for 10 test questions; guardrails block the unsafe set | 🟨 |
| | **P13** Build the 7 agents | Concierge, Triage, Clinical Docs, Lab Results, Pharmacy Safety, Billing, Operations (structured output, low temperature) | Each agent passes its golden set when called directly | 🟨 |
| | **P14** Orchestration, A2A, approvals, Foundry | LangGraph orchestrator, interrupts + approval queue, A2A cards, Foundry-hosted Billing agent, chains, deploy agents | S1–S4 run with agents on Azure; red flag escalates immediately; approval pauses and resumes; one trace covers gateway→orchestrator→agent→tools→services | 🟨 |
| 6 Operate | **P15** Dashboards, logs, error tracking | 6 workbooks, query pack (6 + ≥ 5), error taxonomy, `failed_work` + re-drive, screenshots | All 6 dashboards show live data; "what failed in the last hour, where and why?" answerable | 🟨 |
| | **P16** Alerts, SLOs, runbook, drill | Action group, 12 alerts, SLO tiles, runbook, 5 drills, PIR | Every drill fires an alert that reaches the action group; an outsider can follow the runbook | 🟨 |
| 7 Verify & present | **P17** Testing, security, agent eval | All test levels; k6; security tests; eval sets; telemetry privacy search | Test report done; SC-1..7 met or gaps listed | ⬜ |
| | **P18** Demo, docs, handover | README, 30-min demo, design note, cost cleanup | Demo delivered; resources stopped or deleted | ⬜ |

### Front-end track (parallel from P5)
| Step | Scope | Status |
|---|---|---|
| W1 | Vite + React + TS scaffold, login, role-based routing, API client with correlation id | ✅ |
| W2 | Reception (register, check-in, walk-in), patient (book, appointments, bills, results) | ✅ |
| W3 | Doctor (encounter, notes, orders, prescribe, critical alerts inbox), nurse (vitals, beds), lab, pharmacy, billing screens | ✅ |
| W4 | Chat panel (orchestrator SSE), approval queue, admin ops brief | ✅ |

## 2. Suggested build order inside phases (for a single developer + Claude)

1. `common/` first (it is used by everything), then `identity`, then `doctor_staff` → `patient` → `appointment` (the booking critical path).
2. The event infrastructure (outbox + consumer + SB emulator config) **before** the EMR/Lab/Pharmacy consumers.
3. Local docker-compose early (pulled forward from P9 to P5) so that every service is run end to end as soon as it exists.
4. Azure deployment (P2/P10) can trail local development, but must exist before the observability work (P11, P15, P16).

## 3. Traceability matrix (requirement → spec → test)

| Req | Spec | Tests |
|---|---|---|
| PAT-1 | 03 §2 | T12, unit duplicate key |
| PAT-2 | 03 §2, 06 §2 | T2, audit unit |
| DOC-1 | 03 §3 | unit slot generation |
| APP-1 | 03 §4, ADR-019 | **T1**, k6 |
| APP-2 | 03 §4 | T14 |
| APP-3 | 03 §4, 04 §3 | e2e S2 |
| EMR-1 | 03 §5 | T16 |
| EMR-2 | 03 §5, 04 §3 | contract LabOrdered/PrescriptionIssued |
| LAB-1 | 03 §6, ADR-014 | **T4**, unit flagging |
| PHA-1 | 03 §7 | T6, T17 |
| BIL-1 | 03 §8 | T18 |
| BIL-2 | 03 §8 | **T7** |
| BED-1 | 03 §9 | T15 |
| NOT-1 | 03 §10 | **T3**, T13 |
| IAM-1 | 03 §1, 06 §2 | T2, T11 |
| AG-1 | 05 §2, §4 | T19, golden Concierge |
| AG-2 | 05 §6 | red-flag safety set |
| AG-3 | 05 §3.5 | grounding check |
| AG-4 | 05 §3.4, ADR-014 | T4, approval flow |
| AG-5 | 05 §5 | T6, golden Pharmacy |
| AG-6 | 05 §6.2 | T7, grounding (bill figures) |
| AG-7 | 05 §3.5 | golden Operations (figure → source) |
| NFR perf/avail | 07 §10 | k6, T8 |
| SC-6 privacy | 07 §13 | **T9**, CI log-capture test |
| SC-7 repeatable | ADR-002 | **T10** |

## 4. Open items / to decide later
- **ADR-024 (Phase 2):** APIM tier and network option (Developer + VNet vs Consumption + IP restriction). See 02 §6.
- Redis: deferred. Add it only if the slot search misses p95 < 800 ms under load.
- Microsoft Agent Framework re-implementation of the Operations agent: optional, after P14.
- Azure Managed Grafana for dashboards 1 and 5: optional stretch.
- Team/ownership table: fill in during P1 (single developer by default).
