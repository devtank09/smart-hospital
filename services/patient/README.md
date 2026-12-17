# patient-service

Owns patients, consents and contact history (docs/03 §2, PAT-1, PAT-2). Produces `PatientRegistered
{patient_id, mrn}` on `patient-events` via the outbox. Consumes none. Every read/write of patient data writes an
`audit_log` row; patient-scope denials write an audit row with `outcome=denied` (T2).

| Endpoint | Roles |
|---|---|
| `POST /v1/patients` (requires `consents` with `treatment` + `data_processing` granted) | receptionist, admin |
| `GET /v1/patients/{id}?view=full\|minimal` | patient (own), receptionist, doctor, nurse, admin; lab_technician, pharmacist, billing_officer (+insurance), system always get the minimal view |
| `PUT /v1/patients/{id}` (patients: contact fields only) | patient (own), receptionist, admin |
| `GET /v1/patients?query=&dob=&phone=&page=&page_size=` -> `{items, page, page_size, total}` | receptionist, doctor, nurse, admin |
| `GET` / `POST /v1/patients/{id}/consents` | patient (own), receptionist |
| `GET /v1/patients/{id}/contact` (raw phone/email for system only, masked otherwise) | system, receptionist |
| `GET /v1/patients/{id}/contact-history` (hashed old values only) | patient (own), receptionist, admin |

Duplicates (T12): keyed hash of `lower(first)|lower(last)|dob|phone_e164` with a unique index -> `409
PATIENT_DUPLICATE`, `error.details[] = {"field": "patient_id", "patient_id": "<existing>"}`. MRNs are
`MRN-000123` from an identity column. Phones are normalised to E.164 (`DEFAULT_PHONE_COUNTRY_CODE`, default `+91`).
Logs/telemetry carry only ids and `patient_ref`.

```bash
cd services/patient && python -m uv run --all-packages pytest -q   # needs test Postgres on :55432
uvicorn app.main:create_app --factory --port 8000
```
