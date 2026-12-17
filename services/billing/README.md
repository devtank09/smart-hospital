# billing-service

Billing & Insurance (docs/03 §8; BIL-1, BIL-2, AG-6). Owns tariffs, accounts, charges, invoices, payments and
claims. Consumes `PatientRegistered`, `EncounterClosed`, `LabResultReady`, `MedicationDispensed`,
`PatientAdmitted`, `PatientTransferred`, `PatientDischarged`, `AdmissionCancelled`; produces `InvoiceGenerated`
and `PaymentReceived` (outbox).

## API (`/v1`)
| Endpoint | Roles |
|---|---|
| `POST /invoices` `{account_id}` → itemised invoice (+PDF, `InvoiceGenerated`, `sh.invoices.generated{type}`) | billing_officer |
| `GET /invoices?patient_id=&status=&type=` | billing_officer, admin, system, patient (own only) |
| `GET /invoices/{id}` (lines + payments) | billing_officer, admin, system, patient (own) |
| `GET /invoices/{id}/pdf` → `{url}` (SAS URL when in Blob, else `/pdf/raw`); `GET /invoices/{id}/pdf/raw` | billing_officer, admin, patient (own) |
| `GET /accounts?patient_id=&status=` | billing_officer, admin, system, patient (own) |
| `GET /accounts/{id}/charges` | billing_officer, admin, system |
| `GET /tariffs` | billing_officer, admin, system |
| `POST /payments` `{invoice_id, amount, method: cash\|card\|insurance}` → `paid`/`partially_paid` + `PaymentReceived` | billing_officer |
| `POST /claims/precheck` `{invoice_id, documents?[], insurance_id?}` → findings `{code, message, missing_item?}`; persists the claim (`prechecked`) | billing_officer, system |
| `GET /claims/{id}` | billing_officer, admin, system |
| `POST /claims/{id}/submit` (L2; findings must be empty; in-service mock insurer → `accepted`/`rejected`) | billing_officer |
| `GET /stats/billing` (aggregates only) | admin, billing_officer |

## Rules
- **Accounts**: one rolling OPD account per patient; one IPD account per admission. Charges go to the patient's
  open IPD account if one exists, else the OPD account.
- **Charges** are idempotent on `(source_event_id, tariff_code, source_ref)`; the unit price is copied from the
  tariff onto the charge. Tariffs: `CONSULT-<dept>`, `LAB-<test>`, `BED-<WARD_TYPE>-DAY`, `DRUG-<code>`
  (drug id → code via the shared uuid5 convention, see pharmacy README) and `DRUG-DEFAULT` (default price, no
  claim code) for unknown drugs. Unknown tariff codes are skipped with a warning log.
- **Saga** (docs/04 §8.1): `PatientDischarged` adds `bed_days × BED-<ward_type>-DAY` and auto-generates the IPD
  invoice. **Compensation** (§8.2): `AdmissionCancelled` voids the IPD account and its open charges; no invoice.
- **Invoices** (T18): every open charge is used exactly once (`invoice_lines.charge_id` unique),
  `sum(lines) == subtotal`, `total = subtotal + tax` (`TAX_RATE`, default 0). Numbers `INV-<year>-<6 digits>`
  from an atomic per-year counter.
- **PDF** (reportlab): stored in Blob container `INVOICE_CONTAINER` (`BLOB_CONNECTION_STRING` locally/Azurite, or
  `BLOB_ACCOUNT_URL` + managed identity), else in `INVOICE_LOCAL_DIR` (default `<tmp>/invoices`). Storage failures
  are logged and leave `pdf_blob_path` null; `/pdf/raw` always renders from the DB.
- **Pre-check** findings: `MISSING_DISCHARGE_SUMMARY` (IPD, unless `documents` has `discharge_summary`),
  `MISSING_DIAGNOSIS_CODE` (`diagnosis_code`), `MISSING_INSURANCE_ID` (`insurance_id` field or document),
  `LINE_WITHOUT_CLAIM_CODE`, `AMOUNT_OVER_POLICY_CAP` (`POLICY_CAP`, default 200000).

## Run / test
```bash
cd services/billing
python -m uv run --all-packages uvicorn app.main:create_app --factory --port 8000
python -m uv run --all-packages pytest -q          # needs the test Postgres on localhost:55432
bash ../../scripts/new_migration.sh billing "<message>"   # from repo root
```
