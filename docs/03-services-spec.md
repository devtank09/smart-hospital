# 03 — Microservices Specification

Every service follows the standards in `08-conventions.md`: `/v1` prefix, `/health`, `/ready`, the error
envelope, JWT validation, the outbox and the audit log. This document defines **what each service owns,
its API and its rules**. Field lists are the minimum. Column types are PostgreSQL. Every table also has
`created_at timestamptz` and `updated_at timestamptz`, which are omitted below.

**Common tables in every DB-owning service:** `outbox` (if it produces events), `processed_events` (if it
consumes events), `audit_log` (if it holds restricted data), `failed_work` (doc 07 §9). Their schemas are in §12.

Role abbreviations: PAT patient, REC receptionist, DOC doctor, NUR nurse, LAB lab_technician, PHA pharmacist,
BIL billing_officer, ADM admin, SYS system. **(O)** = own records only (patient scope).

---

## 1. Identity and Access (`identity-service`, DB `identity`) [PDF §4.1, Phase 4]

**Owns:** users, roles, sign-in audit. **Produces:** none. **Consumes:** none.

### Data
| Table | Columns |
|---|---|
| `users` | `id uuid pk`, `username text unique`, `password_hash text` (argon2id), `role text`, `patient_id uuid null`, `staff_id uuid null`, `is_active bool`, `failed_attempts int`, `locked_until timestamptz null` |
| `service_clients` | `client_id text pk`, `secret_hash text`, `agent text` (for example `lab_results`), `scopes text[]` |
| `access_audit` | append-only: `ts`, `user_id`, `role`, `action` (`login.success`, `login.failure`, `token.issued`, `access.denied`), `source_ip`, `reason` |

### API
| Method + path | Roles | Description |
|---|---|---|
| `POST /v1/auth/login` | public | `{username, password}` → `{access_token, token_type, expires_in}`. A failure increments `sh.auth.failures{reason=bad_credentials}`. Lockout after 5 failures for 15 min |
| `POST /v1/auth/token` | public (client creds) | `{client_id, client_secret}` → system token (`role=system`, `agent` claim) |
| `GET /v1/auth/me` | any authenticated | The caller's claims |
| `GET /v1/roles` | ADM | Role list + permission matrix |
| `GET /.well-known/jwks.json` | public | Public keys |
| `POST /v1/audit/access-denied` | SYS (internal) | Optional central collection point for 403s. Services also log locally |

### Rules
- Tokens: RS256, 30 min, `aud=smart-hospital`, `iss=https://identity.smarthospital.local`.
- Seed one synthetic user per persona (plus several patients) through `data/seed_users.py`.

---

## 2. Patient (`patient-service`, DB `patient`) [PAT-1, PAT-2]

**Owns:** patients, consents, contacts. **Produces:** `PatientRegistered`. **Consumes:** none.

### Data
| Table | Columns |
|---|---|
| `patients` | `id uuid pk`, `mrn text unique` (`MRN-000123`), `first_name`, `last_name`, `dob date`, `sex text`, `phone text`, `email text null`, `address text null`, `insurance_provider text null`, `insurance_id text null` (field encryption is a stretch goal), `preferred_language text`, `reminder_channel text` (`sms`/`email`), `is_active bool` |
| `consents` | `id`, `patient_id fk`, `type` (`treatment`, `data_processing`, `ai_assistance`, `reminders`), `granted bool`, `granted_at`, `recorded_by` |
| `contact_history` | `id`, `patient_id`, `field`, `old_value_hash`, `changed_by`, `changed_at` (no raw old values) |

Duplicate key: normalised `(lower(first_name), lower(last_name), dob, phone_e164)`, enforced by a unique index.

### API
| Method + path | Roles | Notes |
|---|---|---|
| `POST /v1/patients` | REC, ADM | Duplicate → **409 `PATIENT_DUPLICATE`** with the existing `patient_id`. Requires the `treatment` + `data_processing` consents |
| `GET /v1/patients/{id}` | PAT(O), REC, DOC, NUR, ADM | Full record. LAB/PHA/BIL get the **minimal** view (`id, mrn, name, dob, sex` + insurance for BIL) via `?view=minimal` (enforced by role, not by the parameter). Audited |
| `PUT /v1/patients/{id}` | PAT(O) contacts only, REC, ADM | Every change audited + `contact_history` |
| `GET /v1/patients?query=&dob=&phone=&page=` | REC, DOC, NUR, ADM | Search, paginated |
| `GET /v1/patients/{id}/consents`, `POST …/consents` | PAT(O), REC | Consent management |
| `GET /v1/patients/{id}/contact` | SYS (concierge/notification), REC | `{preferred_channel, language}` + the masked contact. Backs the `get_patient_contact` tool |

---

## 3. Doctor and Staff (`doctor-staff-service`, DB `doctor_staff`) [DOC-1]

**Owns:** departments, doctors, schedules, slots. **Produces:** none (optionally `SlotsChanged`, v2). **Consumes:** `AppointmentBooked/Rescheduled/Cancelled` (display only, ADR-019).

### Data
| Table | Columns |
|---|---|
| `departments` | `id`, `code` (`DERM`, `CARD`, `GEN`, `ORTH`, `PED`, `ENT`, `EMER`, …), `name`, `block`, `is_public bool` |
| `doctors` | `id`, `staff_id`, `name`, `department_id`, `specialty`, `consultation_fee numeric` (copied to billing tariff by seed), `is_active` |
| `weekly_schedules` | `id`, `doctor_id`, `weekday 0-6`, `start_time`, `end_time`, `slot_minutes int` (default 15) |
| `slots` | `id`, `doctor_id`, `department_id`, `start timestamptz`, `end timestamptz`, `blocked bool`, `block_reason`, `display_status` (`free`/`booked`, eventual); unique `(doctor_id, start)` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `GET /v1/departments` | public | Public data |
| `GET /v1/doctors?department=&page=` | any authenticated | |
| `GET /v1/doctors/{id}` | any authenticated | |
| `GET /v1/doctors/{id}/slots?date=` | any authenticated + SYS | Slot definitions (not booking truth) |
| `GET /v1/slots?department=&date=&from=&to=` | any authenticated + SYS | Used by Appointment |
| `POST /v1/slots/generate` | ADM | `{doctor_id, from_date, to_date}` generates slots from weekly schedules; idempotent |
| `POST /v1/slots` | ADM | Ad-hoc slot |
| `PUT /v1/slots/{id}/block` | ADM, REC | `{blocked, reason}`. Blocking a slot that is booked → 409 |
| CRUD `/v1/doctors`, `/v1/departments`, `/v1/doctors/{id}/schedule` | ADM | |

---

## 4. Appointment (`appointment-service`, DB `appointment`) [APP-1..3]

**Owns:** appointments, waiting list. **Produces:** `AppointmentBooked`, `AppointmentRescheduled`, `AppointmentCancelled`, `PatientCheckedIn`, `WaitlistSlotOffered` [DERIVED], `AppointmentNoShow` [DERIVED]. **Consumes:** none.

### Data
| Table | Columns |
|---|---|
| `appointments` | `id`, `code` (`A-1021`), `patient_id`, `doctor_id`, `department_id`, `slot_id null`, `slot_start timestamptz null`, `type` (`scheduled`/`walk_in`), `status` (`booked`, `checked_in`, `completed`, `cancelled`, `no_show`), `channel` (`agent`/`portal`/`reception`), `checked_in_at`, `consultation_started_at`, `cancel_reason`, `version int` |
| **index** | `UNIQUE (doctor_id, slot_start) WHERE status IN ('booked','checked_in') AND slot_start IS NOT NULL` → no double booking (ADR-019) |
| `waiting_list` | `id`, `patient_id`, `department_id`, `doctor_id null`, `preferred_date`, `status` (`waiting`, `offered`, `accepted`, `expired`), `offered_slot_start`, `offer_expires_at` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `GET /v1/appointments/slots?department=&doctor_id=&date=` | PAT, REC, SYS | **Free slots** = the definitions from Doctor and Staff minus active bookings. p95 < 800 ms |
| `POST /v1/appointments` | PAT(O), REC, SYS(concierge, on behalf of a patient token) | `{patient_id, doctor_id, slot_start, channel}` + header `Idempotency-Key`. A race → **409 `DB_CONFLICT`**. Validates that the slot exists and is not blocked |
| `GET /v1/appointments/{id}` | PAT(O), REC, DOC, NUR, BIL, ADM | |
| `GET /v1/appointments?patient_id=&doctor_id=&date=&status=` | PAT(O), REC, DOC, NUR, ADM | |
| `PUT /v1/appointments/{id}` | PAT(O), REC | Reschedule `{slot_start, doctor_id?}`; optimistic `version` |
| `POST /v1/appointments/{id}/cancel` | PAT(O), REC | Releases the slot → offers it to the first matching waiting-list entry (offer expires in 30 min) |
| `POST /v1/appointments/{id}/checkin` | REC | Sets `checked_in_at` → `PatientCheckedIn` |
| `POST /v1/appointments/walk-in` | REC | `{patient_id, department_id, doctor_id?}` → creates a `walk_in` appointment already checked in |
| `POST /v1/appointments/{id}/start` | DOC | Sets `consultation_started_at` → records `sh.opd.wait_ms` |
| `POST /v1/appointments/{id}/no-show` | REC, SYS | → `sh.appointments.noshow` |
| `POST /v1/waiting-list`, `POST /v1/waiting-list/{id}/accept` | PAT(O), REC | |
| `GET /v1/stats/waits?date=` | ADM, SYS(operations) | Aggregate wait times and no-show rate by department (no patient data) |

### Metrics emitted
`sh.appointments.booked{channel,department}`, `sh.appointments.noshow{department}`, `sh.opd.wait_ms{department}`.

---

## 5. Clinical Records — EMR (`emr-service`, DB `emr`) [EMR-1, EMR-2]

**Owns:** encounters, vitals, notes, diagnoses, allergies, lab orders, prescriptions, summaries, triage notes.
**Produces:** `LabOrdered`, `PrescriptionIssued`, `EncounterClosed`. **Consumes:** `PatientRegistered` (creates an empty chart), `PatientCheckedIn` (opens an encounter), `LabResultReady` (links the result reference), `MedicationDispensed` (marks the prescription dispensed), `PatientAdmitted`/`PatientDischarged` (encounter context).

### Data
| Table | Columns |
|---|---|
| `charts` | `patient_id pk` |
| `allergies` | `id`, `patient_id`, `substance`, `substance_class` (for example `penicillins`), `reaction`, `severity`, `recorded_by` |
| `encounters` | `id`, `patient_id`, `appointment_id null`, `admission_id null`, `type` (`opd`/`ipd`/`walk_in`), `status` (`open`/`closed`), `doctor_id`, `opened_at`, `closed_at` |
| `vitals` | `id`, `encounter_id`, `bp_sys`, `bp_dia`, `pulse`, `temp_c`, `spo2`, `resp_rate`, `weight_kg`, `recorded_by`, `recorded_at` |
| `notes` | `id`, `encounter_id`, `kind` (`complaint`, `findings`, `diagnosis`, `plan`), `current_version int`, `author_id` |
| `note_versions` | `note_id`, `version`, `text`, `author_id`, `created_at`, `amend_reason` (append-only → amendment history) |
| `diagnoses` | `id`, `encounter_id`, `code` (synthetic ICD-like), `description` |
| `lab_orders` | `id`, `encounter_id`, `patient_id`, `tests text[]` (test codes), `ordered_by`, `status`, `result_ref null` |
| `prescriptions` | `id`, `encounter_id`, `patient_id`, `prescriber_id`, `status` (`issued`, `verified`, `dispensed`, `cancelled`) |
| `prescription_items` | `id`, `prescription_id`, `drug_id`, `dose`, `unit`, `frequency`, `days`, `route` |
| `triage_notes` | `id`, `encounter_id`, `urgency` (`emergency`/`urgent`/`standard`/`non_urgent`), `department_code`, `reasons jsonb`, `red_flags jsonb`, `ai_generated bool`, `created_by` |
| `summaries` | `id`, `encounter_id`, `kind` (`encounter`/`discharge`), `status` (`draft`/`approved`/`rejected`), `content jsonb` (statements with `source_ref`), `ai_generated bool`, `approved_by`, `approved_at` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `POST /v1/encounters` | DOC, NUR | Manual open (normally opened by the event) |
| `GET /v1/encounters/{id}` | DOC, NUR, PAT(O) summary-only | **Allergies always included at the top of the response** |
| `GET /v1/patients/{pid}/encounters`, `/allergies`, `/vitals` | DOC, NUR; PHA allergies only; SYS(agents) | Audited |
| `POST /v1/patients/{pid}/allergies` | DOC, NUR | |
| `POST /v1/encounters/{id}/vitals` | NUR, DOC | |
| `POST /v1/encounters/{id}/notes`, `PUT /v1/notes/{id}` (amend with reason) | DOC | Amendment creates a new `note_versions` row |
| `POST /v1/encounters/{id}/orders` | DOC | `{tests:[codes]}` → `LabOrdered` |
| `POST /v1/prescriptions` | DOC | `{encounter_id, items[]}` → `PrescriptionIssued` |
| `GET /v1/prescriptions/{id}` | DOC, PHA, NUR, SYS | |
| `POST /v1/encounters/{id}/triage-notes` | NUR, SYS(triage) | `ai_generated=true` when created by an agent |
| `POST /v1/encounters/{id}/summaries` | SYS(clinical_docs) | Creates a **draft** only |
| `POST /v1/summaries/{id}/approve` `{content}` / `/reject` | DOC | Approval with the edited content |
| `POST /v1/encounters/{id}/close` | DOC | → `EncounterClosed{services:[consultation codes]}` |

### Metrics
`sh.prescriptions.issued`.

---

## 6. Lab (`lab-service`, DB `lab`) [LAB-1, AG-4]

**Owns:** lab orders (copy), samples, results, reference ranges, critical alerts, patient explanations.
**Produces:** `LabResultReady`, `CriticalLabValueDetected`. **Consumes:** `LabOrdered`.

### Data
| Table | Columns |
|---|---|
| `test_catalog` | `code` pk (for example `HB`, `K`, `NA`, `GLU`, `CREAT`, `WBC`, `PLT`, `TROP`), `name`, `test_group` (`haematology`, `biochemistry`, `cardiac`, …), `unit`, `price` |
| `reference_ranges` | `test_code`, `sex null`, `age_min`, `age_max`, `low`, `high`, `critical_low`, `critical_high` |
| `orders` | `id` (= EMR order id), `patient_id`, `encounter_id`, `ordering_doctor_id`, `tests text[]`, `status` (`ordered`, `sample_collected`, `in_progress`, `resulted`), `ordered_at`, `resulted_at` |
| `results` | `id`, `order_id`, `test_code`, `value numeric`, `unit`, `flag` (`normal`/`low`/`high`/`critical_low`/`critical_high`), `entered_by`, `entered_at` |
| `critical_alerts` | `id`, `order_id`, `result_id`, `doctor_id`, `status` (`sent`/`acknowledged`/`late`), `detected_at`, `sent_at`, `acknowledged_at`, `ack_by` |
| `explanations` | `id`, `order_id`, `patient_id`, `text`, `status` (`draft`/`released`/`rejected`), `ai_generated`, `released_by`, `released_at` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `GET /v1/lab/orders?status=` | LAB, DOC | Work queue |
| `PUT /v1/lab/orders/{id}/status` | LAB | Sample tracking |
| `POST /v1/lab/orders/{id}/results` | LAB | `{results:[{test_code,value}]}` → apply the range → flag → `LabResultReady{abnormal}`. Any critical value → `CriticalLabValueDetected` **in the same transaction** (outbox) + a `critical_alerts` row. Records `sh.lab.turnaround_ms{test_group}` |
| `GET /v1/lab/results/{order_id}` | DOC, NUR, LAB, SYS; PAT(O) only once an explanation is `released` | Audited |
| `GET /v1/lab/reference-ranges/{test_code}` | any staff, SYS | |
| `GET /v1/lab/critical-alerts?status=` | DOC, ADM | |
| `POST /v1/lab/critical-alerts/{id}/acknowledge` | DOC | → `sh.lab.critical_alerts{status=acknowledged}` |
| `POST /v1/lab/orders/{id}/explanations` | SYS(lab_results) | Draft only |
| `POST /v1/lab/explanations/{id}/release` / `reject` | DOC | Release makes the result visible to the patient |

### Rules
- Critical lateness checker loop (ADR-023): an alert still `sent` after `CRITICAL_ACK_TARGET_SEC` (default **300 s**) becomes `late` → metric `sh.lab.critical_alerts{status=late}` + log `lab.critical_alert.late` (drives the Sev 1 alert).

---

## 7. Pharmacy and Inventory (`pharmacy-service`, DB `pharmacy`) [PHA-1, AG-5]

**Owns:** drug catalogue, stock, verification queue, safety-check results, dispenses.
**Produces:** `MedicationDispensed`, `StockBelowReorderLevel`. **Consumes:** `PrescriptionIssued`.

### Data
| Table | Columns |
|---|---|
| `drugs` | `id`, `code`, `name`, `generic_name`, `category`, `drug_class` (for allergy matching, for example `penicillins`), `form`, `strength`, `max_daily_dose`, `unit`, `price`, `reorder_level int` |
| `stock` | `drug_id pk`, `quantity int`, `version int` |
| `queue` | `prescription_id pk`, `patient_id`, `items jsonb`, `status` (`pending_check`, `awaiting_pharmacist`, `approved`, `overridden`, `rejected`, `dispensed`), `received_at` |
| `safety_checks` | `id`, `prescription_id`, `warnings jsonb` (`[{type: interaction/allergy/dose/stock, severity, message, source:{doc_id,title,chunk}}]`), `ai_generated`, `created_at` |
| `pharmacist_decisions` | `id`, `prescription_id`, `decision` (`approve`/`override`/`reject`), `reason text` (**required for override/reject**), `pharmacist_id`, `decided_at` |
| `dispenses` | `id`, `prescription_id`, `items jsonb`, `dispensed_by`, `dispensed_at` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `GET /v1/pharmacy/queue?status=` | PHA | |
| `GET /v1/pharmacy/queue/{prescription_id}` | PHA, SYS | Includes the safety-check warnings |
| `POST /v1/pharmacy/queue/{prescription_id}/safety-checks` | SYS(pharmacy_safety) | Stores warnings → status `awaiting_pharmacist` |
| `POST /v1/pharmacy/queue/{prescription_id}/decision` | PHA | `{decision, reason}` |
| `POST /v1/dispense` | PHA | `{prescription_id}`. Requires an `approve`/`override` decision. Decrements stock atomically (`version`) → `MedicationDispensed`; a stock ≤ reorder level → `StockBelowReorderLevel` + `sh.pharmacy.stock_low{category}` |
| `GET /v1/stock?below_reorder=` | PHA, ADM, NUR, SYS | |
| `GET /v1/drugs/{id}` | DOC, PHA, NUR, SYS | |

### Rules
- Deterministic allergy check in code: an item's `drug_class` matches an allergy's `substance_class` → warning severity `high`. The agent adds the interaction and dose warnings from RAG.
- Insufficient stock on dispense → 409 `STOCK_INSUFFICIENT`.

---

## 8. Billing and Insurance (`billing-service`, DB `billing`) [BIL-1, BIL-2, AG-6]

**Owns:** tariffs, accounts, charges, invoices, payments, claims. **Produces:** `InvoiceGenerated`, `PaymentReceived`.
**Consumes:** `PatientRegistered` (creates an account), `EncounterClosed` (consultation charge), `LabResultReady` (test charges), `MedicationDispensed` (drug charges), `PatientAdmitted` (opens an IPD account), `PatientDischarged` (bed-day charges + auto-generates the IPD invoice).

### Data
| Table | Columns |
|---|---|
| `tariffs` | `code` pk (`CONSULT-<dept>`, `LAB-<test>`, `DRUG-<code>`, `BED-<ward_type>-DAY`), `description`, `price numeric(12,2)`, `claim_code` |
| `accounts` | `id`, `patient_id`, `type` (`opd`/`ipd`), `admission_id null`, `status` (`open`/`invoiced`/`void`) |
| `charges` | `id`, `account_id`, `source_event_id` **unique** (idempotency), `tariff_code`, `qty`, `unit_price`, `amount`, `occurred_at` |
| `invoices` | `id`, `number` (`INV-2026-000123`), `account_id`, `patient_id`, `type` (`opd`/`ipd`), `subtotal`, `tax`, `total`, `status` (`issued`/`paid`/`partially_paid`), `pdf_blob_path` |
| `invoice_lines` | `invoice_id`, `charge_id`, `description`, `qty`, `unit_price`, `amount` |
| `payments` | `id`, `invoice_id`, `amount`, `method` (`cash`/`card`/`insurance`), `received_at` |
| `claims` | `id`, `invoice_id`, `insurer` (mock), `status` (`draft`/`prechecked`/`awaiting_approval`/`submitted`/`rejected`/`accepted`), `documents jsonb`, `precheck_findings jsonb` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `POST /v1/invoices` | BIL | `{account_id}` → itemised invoice; **sum(lines) == subtotal** invariant; PDF to Blob → `InvoiceGenerated` + `sh.invoices.generated{type}` |
| `GET /v1/invoices/{id}` | BIL, PAT(O), ADM, SYS | Backs the `get_invoice` tool |
| `GET /v1/accounts/{id}/charges` | BIL, SYS | Backs the `get_charges` tool |
| `GET /v1/invoices/{id}/pdf` | BIL, PAT(O) | Short-lived SAS redirect |
| `POST /v1/payments` | BIL | → `PaymentReceived` |
| `POST /v1/claims/precheck` | BIL, SYS | `{invoice_id}` → deterministic rule findings: missing discharge summary, missing approved diagnosis code, missing insurance id, a line without a claim code, an amount over the policy cap. Backs `precheck_claim` |
| `POST /v1/claims/{id}/submit` | BIL (after approval, L2) | Calls `POST /mock-insurer/v1/claims` (a mock inside billing) |
| `GET /v1/stats/billing` | ADM | Aggregates only |

---

## 9. Bed and Ward (`bed-ward-service`, DB `bed_ward`) [BED-1]

**Owns:** wards, beds, admissions. **Produces:** `PatientAdmitted`, `PatientDischarged`, `PatientTransferred` [DERIVED], `AdmissionCancelled` [DERIVED, saga compensation]. **Consumes:** none.

### Data
| Table | Columns |
|---|---|
| `wards` | `id`, `code`, `name`, `type` (`general`/`icu`/`private`/`pediatric`), `capacity` |
| `beds` | `id`, `ward_id`, `label`, `status` (`free`/`occupied`/`cleaning`/`maintenance`), `current_admission_id null` |
| `admissions` | `id`, `patient_id`, `bed_id`, `admitting_doctor_id`, `status` (`active`/`discharged`/`cancelled`), `admitted_at`, `discharged_at`, `reason_code` |
| **constraint** | `UNIQUE (bed_id) WHERE status='active'` → one patient per bed; `UNIQUE (patient_id) WHERE status='active'` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `POST /v1/admissions` | NUR, DOC | `{patient_id, bed_id, admitting_doctor_id}` → `PatientAdmitted`; an occupied bed → 409 |
| `POST /v1/admissions/{id}/transfer` | NUR | `{to_bed_id}` → `PatientTransferred` |
| `POST /v1/admissions/{id}/discharge` | NUR, DOC | → `PatientDischarged`; bed → `cleaning` |
| `POST /v1/admissions/{id}/cancel` | NUR, ADM | Only within 2 h of admission → `AdmissionCancelled` |
| `PUT /v1/beds/{id}` | NUR, ADM | Status changes |
| `GET /v1/wards`, `GET /v1/beds?ward=&status=` | NUR, DOC, REC, ADM, SYS | |
| `GET /v1/occupancy` | NUR, ADM, SYS(operations) | Per-ward ratio; also published as the gauge `sh.beds.occupancy_ratio{ward}` |

---

## 10. Notification (`notification-service`, DB `notification`) [NOT-1]

**Owns:** templates, scheduled notifications, delivery attempts. **Produces:** none. **Consumes:** `PatientRegistered`, `AppointmentBooked/Rescheduled/Cancelled`, `WaitlistSlotOffered`, `LabResultReady`, `CriticalLabValueDetected`, `StockBelowReorderLevel`, `PatientAdmitted/Discharged`, `InvoiceGenerated`, `PaymentReceived`.

### Data
| Table | Columns |
|---|---|
| `templates` | `code` pk (`appt_confirmed`, `appt_reminder_24h`, `appt_reminder_2h`, `appt_cancelled`, `waitlist_offer`, `critical_lab_doctor`, `result_ready`, `stock_low`, `invoice_ready`, `discharge_instructions`), `channel`, `body` (Jinja2) |
| `notifications` | `id`, `idempotency_key` **unique** (for example `appt:<appointment_id>:reminder_24h`, `critical:<event_id>`), `recipient_type` (`patient`/`staff`), `recipient_id`, `channel` (`sms`/`email`/`in_app`), `template_code`, `payload jsonb` (IDs only), `due_at`, `status` (`scheduled`/`sent`/`failed`/`cancelled`), `attempts int`, `last_error_code`, `sent_at` |

### API
| Method + path | Roles | Notes |
|---|---|---|
| `POST /v1/notifications` | SYS, staff roles | Idempotent on `idempotency_key` (a duplicate returns the existing row with 200) |
| `GET /v1/notifications/{id}` | sender, ADM | Delivery status |
| `GET /v1/notifications?recipient_id=` | PAT(O), staff (own) | Inbox for the in-app channel (the web UI shows doctor alerts here) |
| `GET /mock/outbox` | dev only | The mock SMS/email provider's sent log |

### Rules
- `AppointmentBooked` → send the confirmation now + schedule **24 h** and **2 h** reminders (skipped when already past). Reschedule → cancel and re-create. Cancel → cancel the pending reminders.
- Sender loop: due rows `FOR UPDATE SKIP LOCKED`; the mock provider fails at random 5% of the time (configurable) → retry with backoff (1, 2, 4, 8, 16 min), max 5 → `failed` + a `failed_work` row.
- Mock providers resolve contact details by calling Patient `GET /v1/patients/{id}/contact` with a system token. **Contact details are never stored in `payload` or logs.**

---

## 11. Orchestrator data (owned by `orchestrator`, DB `orchestrator`)

Defined in `05-agents-spec.md §3`: `approval_tasks`, `conversations`, `preferences` (consented long-term memory), the LangGraph checkpoint tables, `processed_events`, `audit_log`.

---

## 12. Shared table schemas (from `common`)

```sql
CREATE TABLE outbox (
  event_id uuid PRIMARY KEY,
  event_type text NOT NULL,
  topic text NOT NULL,
  payload jsonb NOT NULL,            -- full envelope
  status text NOT NULL DEFAULT 'pending',   -- pending | sent | failed
  attempts int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  sent_at timestamptz
);
CREATE INDEX ON outbox (status, created_at);

CREATE TABLE processed_events (
  event_id uuid PRIMARY KEY,
  event_type text NOT NULL,
  processed_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (           -- INSERT/SELECT only for the service role
  id bigserial PRIMARY KEY,
  ts timestamptz NOT NULL DEFAULT now(),
  actor_id text NOT NULL,          -- user id or client id (not a name)
  actor_role text NOT NULL,
  action text NOT NULL,            -- read | create | update | delete | approve | deny
  resource_type text NOT NULL,     -- patient | encounter | lab_result | prescription | …
  resource_id text NOT NULL,
  patient_ref text,
  purpose text,                    -- treatment | billing | operations | agent:<name> | self
  outcome text NOT NULL,           -- success | denied
  source_ip text,
  correlation_id text,
  ai_agent text                    -- set when performed via an agent
);

CREATE TABLE failed_work (
  id bigserial PRIMARY KEY,
  kind text NOT NULL,              -- dead_letter | notification | approval_expired
  ref text NOT NULL,
  error_code text NOT NULL,
  detail jsonb,                    -- no PII
  status text NOT NULL DEFAULT 'open',   -- open | redriven | resolved
  created_at timestamptz NOT NULL DEFAULT now()
);
-- Re-drive endpoint (each service): POST /v1/admin/failed-work/{id}/redrive  (roles: ADM, SRE-ops via SYS)
```
