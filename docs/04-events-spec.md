# 04 — Events Specification

## 1. Rules [PDF §4.3]

- Events are **facts in the past tense**, published **only through the outbox**.
- Delivery is **at least once**, so every consumer is **idempotent** (`processed_events`).
- **No clinical free text and no names** in events. They carry identifiers and references only.
- Non-breaking change = add optional fields. Breaking change = bump `event_version` and support both versions during migration.
- Every event carries `correlation_id` and `traceparent` so that the consumer **continues the same trace**.
- JSON Schemas live in `events/schemas/<EventType>.v<version>.json`, with examples in `events/examples/`. Contract tests validate producers and consumers against them.

## 2. Envelope (v1)

```json
{
  "event_id": "uuid",                     // idempotency key
  "event_type": "AppointmentBooked",
  "event_version": 1,
  "occurred_at": "2026-12-17T09:14:22Z",  // UTC, ISO-8601
  "producer": "appointment-service",
  "correlation_id": "c-8841",
  "traceparent": "00-<trace-id>-<span-id>-01",
  "patient_ref": "p_7f3a91c2d4e5",        // HMAC (ADR-017); null if not patient-related
  "data": { }
}
```

Service Bus message mapping: `message_id = event_id`, `subject = event_type`,
`application_properties = {event_type, event_version, correlation_id, traceparent}`,
`content_type = application/json`, body = the full envelope.

## 3. Catalogue [PDF §4.2 + DERIVED]

| Event | Producer → topic | Consumers (subscription name) | `data` fields |
|---|---|---|---|
| `PatientRegistered` | patient → `patient-events` | billing, emr, notification | `patient_id`, `mrn` |
| `AppointmentBooked` | appointment → `appointment-events` | notification, doctor-staff, agent-layer | `appointment_id`, `patient_id`, `doctor_id`, `department_code`, `slot_start`, `channel` |
| `AppointmentRescheduled` | appointment | notification, doctor-staff, agent-layer | `appointment_id`, `patient_id`, `doctor_id`, `old_slot_start`, `new_slot_start` |
| `AppointmentCancelled` | appointment | notification, doctor-staff, agent-layer | `appointment_id`, `patient_id`, `doctor_id`, `slot_start`, `reason_code` |
| `PatientCheckedIn` | appointment | emr, agent-layer | `appointment_id`, `patient_id`, `doctor_id`, `department_code`, `checked_in_at`, `type` |
| `WaitlistSlotOffered` [D] | appointment | notification | `waitlist_id`, `patient_id`, `slot_start`, `doctor_id`, `offer_expires_at` |
| `AppointmentNoShow` [D] | appointment | agent-layer | `appointment_id`, `department_code` |
| `LabOrdered` | emr → `emr-events` | lab | `order_id`, `encounter_id`, `patient_id`, `ordering_doctor_id`, `tests[]` |
| `PrescriptionIssued` | emr | pharmacy, agent-layer | `prescription_id`, `encounter_id`, `patient_id`, `prescriber_id`, `items[{drug_id, dose, unit, frequency, days, route}]` |
| `EncounterClosed` | emr | billing, agent-layer | `encounter_id`, `patient_id`, `doctor_id`, `department_code`, `services[]` (tariff codes) |
| `LabResultReady` | lab → `lab-events` | emr, notification, billing, agent-layer | `order_id`, `patient_id`, `ordering_doctor_id`, `result_ref`, `abnormal: bool`, `test_codes[]` |
| `CriticalLabValueDetected` | lab | notification, agent-layer | `alert_id`, `order_id`, `patient_id`, `ordering_doctor_id`, `test_code`, `flag` (`critical_high`/`critical_low`), **`value`** ¹ |
| `MedicationDispensed` | pharmacy → `pharmacy-events` | billing, emr | `dispense_id`, `prescription_id`, `patient_id`, `items[{drug_id, qty}]` |
| `StockBelowReorderLevel` | pharmacy | notification, agent-layer | `drug_id`, `category`, `level`, `reorder_level` |
| `PatientAdmitted` | bed-ward → `bed-events` | billing, emr, notification, agent-layer | `admission_id`, `patient_id`, `bed_id`, `ward_code`, `ward_type`, `admitted_at` |
| `PatientTransferred` [D] | bed-ward | billing, agent-layer | `admission_id`, `from_bed_id`, `to_bed_id`, `ward_type` |
| `PatientDischarged` | bed-ward | billing, emr, notification, agent-layer | `admission_id`, `patient_id`, `bed_id`, `discharged_at`, `bed_days`, `ward_type` |
| `AdmissionCancelled` [D] | bed-ward | billing, emr | `admission_id`, `patient_id`, `reason_code` |
| `InvoiceGenerated` | billing → `billing-events` | notification | `invoice_id`, `patient_id`, `amount`, `type` |
| `PaymentReceived` | billing | notification | `invoice_id`, `payment_id`, `amount` |

¹ `value` is in the event body because [PDF §4.2] lists it as a key field. It is PHI, so it must **never** be
logged, put on a span attribute, or appear in a metric. Consumers use it only for the alert content.

## 4. Topics and subscriptions (ADR-009)

Every subscription: `max_delivery_count=10`, `lock_duration=PT60S`, `dead_lettering_on_message_expiration=true`,
`default_message_time_to_live=P7D`, and a SQL filter `event_type IN (...)`.

| Topic | Subscription → filter |
|---|---|
| `patient-events` | `billing`, `emr`, `notification` → `PatientRegistered` |
| `appointment-events` | `notification` → Booked, Rescheduled, Cancelled, WaitlistSlotOffered · `doctor-staff` → Booked, Rescheduled, Cancelled · `emr` → PatientCheckedIn · `agent-layer` → Booked, Rescheduled, Cancelled, PatientCheckedIn, AppointmentNoShow |
| `emr-events` | `lab` → LabOrdered · `pharmacy` → PrescriptionIssued · `billing` → EncounterClosed · `agent-layer` → PrescriptionIssued, EncounterClosed |
| `lab-events` | `emr` → LabResultReady · `billing` → LabResultReady · `notification` → LabResultReady, CriticalLabValueDetected · `agent-layer` → LabResultReady, CriticalLabValueDetected |
| `pharmacy-events` | `billing` → MedicationDispensed · `emr` → MedicationDispensed · `notification` → StockBelowReorderLevel · `agent-layer` → StockBelowReorderLevel |
| `bed-events` | `billing` → all · `emr` → Admitted, Discharged, AdmissionCancelled · `notification` → Admitted, Discharged · `agent-layer` → Admitted, Transferred, Discharged |
| `billing-events` | `notification` → InvoiceGenerated, PaymentReceived |

Critical topics for the backlog alert: **`lab-events`, `emr-events`** (prescriptions).

## 5. Outbox relay (`common.outbox`)

1. A business change + `INSERT INTO outbox` happen in **one DB transaction**. `publish_event(session, type, data, patient_id)` builds the envelope and captures the current `traceparent` and `correlation_id`.
2. The relay loop (every 500 ms, batch 50, `FOR UPDATE SKIP LOCKED`) sends to the topic inside span `event.publish` (attributes `event_type` and `event_id`), then sets `status='sent'`, `sent_at`. It increments `sh.events.published{event_type,service}`.
3. On failure it increments `attempts` with backoff. After 10 attempts it marks the row `failed`, writes `EVENT_PUBLISH_FAILED` to the log, and adds a `failed_work` row.
4. Metric for the dashboard: outbox backlog = count of `pending` rows (exported as the observable gauge `sh.outbox.pending{service}` [DERIVED]).

## 6. Consumer base (`common.consumer`)

```
receive → parse + validate envelope against JSON Schema
  invalid → dead-letter immediately (reason=VALIDATION_ERROR), sh.events.dead_lettered++, log EVENT_DEAD_LETTER
  event_id in processed_events → complete (duplicate), log event.duplicate
  extract traceparent → span event.consume (event_type, event_id, delivery_count) as child of the producer span
  BEGIN; handler(event); INSERT processed_events; COMMIT     -- same transaction
  complete message; sh.events.consumed++; sh.events.latency_ms = now - occurred_at
  transient error → abandon (redelivery; Service Bus counts deliveries) → after max → DLQ
  non-transient error → dead-letter with reason = error code
```

Handlers that call external side effects (for example sending a notification) must use a **unique idempotency key**
derived from `event_id`, because the DB transaction cannot cover the external call.

## 7. Dead-letter handling

- Each service runs a DLQ watcher: it reads its subscriptions' `$DeadLetterQueue` (peek), and records a `failed_work` row + metric for each message.
- Re-drive: `POST /v1/admin/failed-work/{id}/redrive` re-publishes the original message to the topic (with the same `event_id`, which is safe because consumers are idempotent).
- Alerts: any DLQ message older than 15 min, or more than 5 in 10 min → Sev 2.

## 8. Sagas (choreography)

### 8.1 Admission → discharge → invoice
```mermaid
sequenceDiagram
  participant BW as Bed & Ward
  participant BIL as Billing
  participant EMR
  participant PH as Pharmacy
  participant N as Notification
  participant OR as Orchestrator/Agents
  BW->>BIL: PatientAdmitted (open IPD account)
  BW->>EMR: PatientAdmitted (IPD encounter)
  PH->>BIL: MedicationDispensed (drug charges)
  Note over OR,EMR: Doctor asks for discharge summary → Clinical Docs draft → doctor approves (L2)
  BW->>BIL: PatientDischarged (bed_days × BED-<type>-DAY, close account, generate invoice)
  BIL->>N: InvoiceGenerated (bill ready + discharge instructions)
  OR->>BIL: Billing agent precheck_claim (L2 → officer approves submission)
```
Saga state is visible on dashboard 4 ("saga progress for admissions"): a query joins the event logs
by `correlation_id`, which is the admission's correlation id and is carried through every step.

### 8.2 Compensation: cancelled admission
`AdmissionCancelled` → Billing voids the IPD account and its charges (`status='void'`). EMR marks the IPD encounter
`entered_in_error`. The bed is already released by Bed and Ward. No invoice is generated.

### 8.3 Consultation flow
`PatientCheckedIn` → EMR opens an encounter → `LabOrdered` → Lab → `LabResultReady` → EMR links + Billing charges →
`PrescriptionIssued` → Pharmacy queue (+ Safety agent) → `MedicationDispensed` → Billing → `EncounterClosed` →
Billing consultation charge → the billing officer generates the OPD invoice → `InvoiceGenerated`.
