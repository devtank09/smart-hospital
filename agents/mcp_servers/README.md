# mcp-servers

All MCP tool servers of the agent layer (docs/05 §4, ADR-010) in one container. Each server is an
`mcp` SDK v2 `MCPServer` served over **streamable HTTP** (stateless, JSON responses) at
`/mcp/<server>/mcp`. `/health` and `/ready` are plain HTTP.

Every tool forwards the caller's `Authorization: Bearer <jwt>` (plus `x-correlation-id` and `traceparent`)
to the owning service, emits a `tool.call` span (`tool`, `status`, `duration_ms`), writes no PHI to
telemetry, and returns a JSON object (list responses are wrapped as `{"items": [...]}`).
Service errors come back as MCP tool errors `[CODE] message` (`sh_agents.tools.McpToolClient` raises `AppError(code)`).

| Server | Tools | Backend |
|---|---|---|
| `appointment` | `search_slots(department, date, part_of_day?)`, `book_appointment(slot_start, doctor_id, patient_id, confirmed, thread_id?)`, `reschedule(appointment_id, new_slot_start, confirmed, doctor_id?)`, `cancel(appointment_id, confirmed)`, `list_my_appointments(patient_id)` | appointment-service |
| `patient` | `get_patient_contact(patient_id)` | patient-service |
| `doctor` | `list_departments()` | doctor-staff-service |
| `emr` | `get_encounter`, `get_vitals(encounter_id, patient_id?)`, `get_allergies(patient_id)`, `get_orders(encounter_id)`, `create_triage_note(...)`, `save_summary_draft(encounter_id, kind, statements[{text, source_ref}])`, `get_prescription(prescription_id)` | emr-service |
| `lab` | `get_result(order_id)`, `get_reference_range(test_code)`, `get_results(encounter_id)`, `notify_doctor(alert_id, doctor_id, idempotency_key)`, `save_explanation_draft(order_id, text)` | lab-service, notification-service |
| `pharmacy` | `check_stock(drug_id)`, `get_drug(drug_id)`, `save_safety_check(prescription_id, warnings[])` | pharmacy-service |
| `billing` | `get_invoice(invoice_id)`, `get_charges(account_id)`, `precheck_claim(invoice_id)` | billing-service |
| `ops` | `get_occupancy()`, `get_waiting_times(date)`, `get_stock_alerts()`, `query_metrics(query_id, timespan)` | bed-ward, appointment, pharmacy, Log Analytics |

Safety rules enforced here:
- `book_appointment`, `reschedule`, `cancel` are **rejected** (`VALIDATION_ERROR: Patient confirmation required`)
  unless `confirmed=true`. `book_appointment` sends `Idempotency-Key = <thread_id|patient_id>:<doctor_id>:<slot_start>`.
- `notify_doctor` posts an in-app `critical_lab_doctor` notification with the given idempotency key.
- `query_metrics` runs only the **named** KQL queries in `app/kql.py` (`QUERIES`); no free-form KQL.
  Without `LOG_ANALYTICS_WORKSPACE_ID` (or on any failure) it returns `{"error": "metrics unavailable"}`.

Configuration: `APPOINTMENT_URL`, `PATIENT_URL`, `DOCTOR_STAFF_URL`, `EMR_URL`, `LAB_URL`, `PHARMACY_URL`,
`BILLING_URL`, `BED_WARD_URL`, `NOTIFICATION_URL` (defaults `http://<name>-service:8000`),
`LOG_ANALYTICS_WORKSPACE_ID`, telemetry keys.

Run locally: `cd agents/mcp_servers && uv run --all-packages uvicorn app.main:app --port 8010`.
Tests: `cd agents/mcp_servers && python -m uv run --all-packages pytest -q -p no:cacheprovider`.
