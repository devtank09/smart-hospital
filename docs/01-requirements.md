# 01 — Requirements

> **Training exercise.** The AI agents provide decision support only and must never be used for real
> clinical decisions. Use **synthetic data only** [PDF cover].

## 1. Client and problem [PDF §1.1–1.2]

**CityCare Multi-Specialty Hospital** (fictional) has 300 beds, 4 OPD blocks, a 24-hour emergency department, an in-house lab and
pharmacy, and about 2,000 OPD visits a day.

| Challenge | Impact | Addressed by |
|---|---|---|
| Phone/counter booking | Queues, double bookings, 20–25% no-shows | Appointment svc, Concierge agent, Notification reminders |
| Records spread across departments | Repeated questions and tests | EMR svc, Clinical Documentation agent |
| Manual lab result delivery | Critical values noticed late | Lab svc, critical-value events, Lab Results agent |
| Prescriptions checked from memory | Interactions, allergy conflicts, stock-outs | Pharmacy svc, Pharmacy Safety agent |
| Billing prepared at discharge | Disputes, rejected claims | Billing svc (event-driven charges), Billing agent |
| No real-time operations view | Late discovery of bed or staff gaps and IT problems | Operations agent, observability stack |

## 2. Objectives [PDF §1.3]

1. At least **9 business microservices + Identity service + API gateway**, each owning its data and communicating through APIs and events.
2. **7 AI agents + 1 orchestrator** (booking, triage, documentation, lab results, medication safety, billing, operations).
3. **Clinicians stay in control:** clinically sensitive agent actions need human approval and are audited.
4. **Privacy by design:** RBAC, encryption, audit trail, pseudonymised telemetry, synthetic data.
5. **Full observability:** traces, metrics, structured logs, error tracking, dashboards, alerts, SLOs, a tested runbook.
6. **Everything containerised**, deployed to Azure from scripts and CI/CD.

## 3. Personas [PDF §1.4]

| Role key (JWT `role`) | Persona | Needs |
|---|---|---|
| `patient` | Patient | Book, reschedule and cancel; reminders; view reports and bills; ask questions in plain language |
| `receptionist` | Receptionist | Register patients, check in, walk-ins, doctor schedules |
| `doctor` | Doctor | History, consultation notes, orders, prescriptions, review AI drafts |
| `nurse` | Nurse | Vitals, triage, ward and bed status |
| `lab_technician` | Lab technician | Receive orders, enter results, flag critical values |
| `pharmacist` | Pharmacist | Verify prescriptions, check interactions and stock, dispense |
| `billing_officer` | Billing officer | Invoices, claim pre-check, payments |
| `admin` | Hospital administrator | Operations view; manage doctors, departments, wards |
| `sre` | Site reliability engineer | Platform health with **no access to patient content** |
| `system` | Machine identity [DERIVED, ADR-007] | Orchestrator and agents acting on events |

## 4. Scope [PDF §1.5]

**In scope:** web APIs and a simple React UI, 9 business services + Identity + APIM, Service Bus events, 7 agents + an orchestrator (Azure OpenAI, RAG, MCP, A2A, memory, guardrails), Azure Container Apps, full observability, synthetic data, automated tests.

**Out of scope:** real patient data, HL7/FHIR/PACS integration, medical devices, a real payment gateway or insurer (both are **mocked**), clinical validation or certification, native mobile apps.

## 5. Functional requirements — services [PDF §2.1]

| ID | Story | Acceptance criteria |
|---|---|---|
| **PAT-1** | Receptionist registers a patient with demographics and consent | Unique patient id; **duplicate check on name + DOB + phone**; consent recorded; `PatientRegistered` published |
| **PAT-2** | Patient views and updates contact details | Only the patient and authorised staff can read or change them; **every change audited** |
| **DOC-1** | Admin manages doctors, departments and weekly availability | Slots can be created, blocked and queried by department + date |
| **APP-1** | Patient books with a doctor or department | Only free slots can be booked; **no double booking under concurrent requests**; confirmation sent |
| **APP-2** | Patient or receptionist reschedules or cancels | Slot released; **waiting-list patient offered the slot**; events published |
| **APP-3** | Receptionist checks a patient in | Check-in time stored; `PatientCheckedIn` opens an encounter |
| **EMR-1** | Doctor records an encounter (complaints, vitals, diagnosis, plan) | Notes saved with author and time; **amendments keep history**; allergies shown prominently |
| **EMR-2** | Doctor orders lab tests and issues prescriptions | `LabOrdered` and `PrescriptionIssued` published; orders visible to lab and pharmacy |
| **LAB-1** | Lab tech enters results with reference ranges | Out-of-range values flagged; critical values raise `CriticalLabValueDetected` **within 1 minute** |
| **PHA-1** | Pharmacist verifies and dispenses | Stock reduced on dispense; low-stock alert at reorder level; dispense recorded |
| **BIL-1** | Billing officer generates an itemised invoice (consultation, tests, medicines, stay) | Charges collected **from events**; totals reconcile; PDF stored |
| **BIL-2** | Billing officer pre-checks an insurance claim | Missing documents and coding issues listed before submission |
| **BED-1** | Nurse admits, transfers and discharges; tracks beds | **One patient per bed at a time**; occupancy updated; `PatientAdmitted` and `PatientDischarged` published |
| **NOT-1** | Patient receives reminders by SMS or email (mock) | Reminders sent **24 h and 2 h** before the visit; failures retried; delivery status stored |
| **IAM-1** | Any user signs in and gets their role's permissions only | Token-based; forbidden calls return **403 and are audited** |

## 6. Functional requirements — agents [PDF §2.2]

| ID | Story | Acceptance criteria |
|---|---|---|
| **AG-1** | Patient books or reschedules by chat | Agent confirms details, books through the appointment tools and reports the confirmed slot; **no booking without patient confirmation** |
| **AG-2** | Nurse gets a triage suggestion | Suggested urgency + department with reasons; **red flags → immediate human escalation + emergency advice**; **no diagnosis** |
| **AG-3** | Doctor gets draft encounter and discharge summaries | Draft uses **only recorded data**; doctor edits and **approves before save** |
| **AG-4** | Doctor alerted to abnormal and critical results | Critical alert within 1 minute; patient-facing explanation **released only after doctor approval** |
| **AG-5** | Pharmacist sees interaction, allergy and dose warnings | Warnings **cite the knowledge-base source**; pharmacist approves or overrides **with a reason** |
| **AG-6** | Billing officer gets claim pre-checks and bill explanations | Findings list missing items; explanation **matches invoice data exactly** |
| **AG-7** | Admin gets a daily ops brief and surge warnings | Covers occupancy, waits, no-show risk and stock; **every figure traces to a metric or query** |

## 7. Non-functional requirements [PDF §2.3]

| Area | Target |
|---|---|
| Performance | Slot search + booking API **p95 < 800 ms** under test load; agent chat first response **p95 < 5 s** |
| Availability | Gateway + booking path **99.5%** in the test period; failure of one non-critical service must not stop booking |
| Scalability | Stateless services scale horizontally; scale rules for gateway, appointment and agent services |
| Resilience | Timeouts, retries with backoff, circuit breakers on outbound calls; events retried and dead-lettered; idempotent consumers |
| Security | Token auth, RBAC, secrets in Key Vault, managed identity, internal-only service ingress |
| Privacy | Data minimised; telemetry pseudonymised; audit for every read or write of clinical records |
| Observability | End-to-end tracing, structured logs, metrics, dashboards, alerts, SLOs (doc 07) |
| Maintainability | Independent deployability, versioned APIs, contract tests, IaC, README per service |

## 8. Success criteria [PDF §1.7]

- [ ] **SC-1** All 5 end-to-end scenarios (§9) run on the deployed platform, with traces that show every service and agent involved.
- [ ] **SC-2** No shared databases; all cross-service flows use APIs or events.
- [ ] **SC-3** Every agent action that affects a patient is audited; prescriptions, result release and clinical summaries require human approval.
- [ ] **SC-4** Agents pass the safety test set (no diagnosis, correct emergency escalation, no cross-patient disclosure).
- [ ] **SC-5** 6 dashboards show live data; all alerts in doc 07 §7 fire during the drill and reach the action group.
- [ ] **SC-6** Telemetry contains no patient names, contact details or free-text clinical notes.
- [ ] **SC-7** Deployed from scripts + CI/CD; recreatable in a new resource group.

## 9. End-to-end scenarios [PDF §8]

Each scenario must be demonstrated with its **trace, key logs and dashboard**.

### S1 — Patient books through the Concierge Agent
1. Patient: "I need a skin doctor tomorrow morning" → gateway → orchestrator (trace starts, token validated)
2. Input guardrails pass → routed to Concierge (`guardrail.check` span)
3. `search_slots(dermatology, tomorrow)` via MCP → Appointment + Doctor services (`tool.call` span)
4. Agent proposes 2 slots; the patient confirms one (confirmation stored in workflow state)
5. Booking created; slot locked (`AppointmentBooked` via outbox)
6. Reminder scheduled; confirmation sent (mock) (`event.consume` span; notification record)
7. `sh.appointments.booked{channel=agent}` increments

### S2 — Walk-in: consultation, lab test, prescription
1. Receptionist registers and checks in → `PatientRegistered`, `PatientCheckedIn`
2. Nurse records vitals; Triage suggests urgency and department, no red flags (labelled AI-generated; `sh.agent.runs`)
3. Doctor opens the encounter, records findings, orders a blood test → `LabOrdered`
4. Lab enters results, abnormal flagged → `LabResultReady`; `sh.lab.turnaround_ms`
5. Doctor prescribes → `PrescriptionIssued`
6. Pharmacy Safety flags an interaction; pharmacist adjusts with a reason (warning with citation; approval recorded)
7. Dispensed, stock updated, charges collected, invoice generated → `MedicationDispensed`, `InvoiceGenerated`

### S3 — Critical lab value escalation
1. Lab tech enters a critically high value → `CriticalLabValueDetected`
2. Doctor notified at once; delivery recorded → `sh.lab.critical_alerts{status=sent}`
3. Doctor acknowledges within target → status `acknowledged`, within SLO
4. Lab Results Agent drafts a patient explanation; doctor reviews and releases → `sh.agent.approvals{outcome=approved}`
5. If not acknowledged in time → "Critical lab alert late" alert, clinical lead paged

### S4 — Admission, discharge and billing
1. Admit and assign a bed → `PatientAdmitted`; occupancy gauge
2. Daily charges and medicines accumulate from events → charges recorded
3. Doctor requests a discharge summary; Clinical Documentation drafts it from records; doctor edits and approves (draft with sources; approval recorded)
4. Discharge recorded; bed released → `PatientDischarged`
5. Invoice generated; Billing agent pre-checks the claim and lists missing items
6. Patient receives the bill explanation and discharge instructions (delivery status stored)

### S5 — Surge and incident
1. Simulated morning surge (load test) → dashboard 3 shows waits rising
2. Operations Agent produces a surge warning (brief cites metrics)
3. Fault injected (drill 1 or 2) → alert fires; app map shows the failing service
4. On-call follows the runbook → time to detect and to recover recorded
5. Service restored; post-incident review written

## 10. Deliverables [PDF §12.1]

Source repo with READMEs · images in ACR · IaC + CI/CD · OpenAPI for all services · event catalogue with schemas · synthetic data scripts + KB source list · agent design note · monitoring pack (instrumentation, 6 dashboard templates, query pack, alert rules, runbook, error catalogue, screenshots) · incident drill report + 1 post-incident review · test report · demo covering the 5 scenarios.

## 11. Assessment rubric (100 marks) [PDF §12.2]

| Area | Marks |
|---|---|
| Microservices design and implementation | 18 |
| Events and integration | 10 |
| AI agents | 17 |
| Safety and security | 12 |
| **Monitoring and observability** (tracing 6, logging/queries 3, error tracking/health 3, dashboards 5, alerts/SLOs/runbook 3, drill 2) | **22** |
| Containerisation, deployment, CI/CD | 11 |
| Testing and evaluation | 6 |
| Documentation and demo | 4 |
