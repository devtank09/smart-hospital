# pharmacy-service

Pharmacy & Inventory (docs/03 §7; PHA-1, AG-5). Owns the drug catalogue, stock, the verification queue,
safety-check results, pharmacist decisions and dispenses. Consumes `PrescriptionIssued`; produces
`MedicationDispensed` and `StockBelowReorderLevel` (outbox).

## API (`/v1`)
| Endpoint | Roles |
|---|---|
| `GET /pharmacy/queue?status=` | pharmacist, system |
| `GET /pharmacy/queue/{prescription_id}` (items enriched with drug class/qty/stock, latest warnings, decision, dispense) | pharmacist, system |
| `POST /pharmacy/queue/{prescription_id}/safety-checks` `{warnings[], allergies?[{substance,substance_class}], ai_generated}` | system (pharmacy_safety), pharmacist |
| `POST /pharmacy/queue/{prescription_id}/decision` `{decision: approve\|override\|reject, reason}` (reason required for override/reject → 422) | pharmacist |
| `POST /dispense` `{prescription_id}` (needs approve/override → else 409; `STOCK_INSUFFICIENT` 409) | pharmacist |
| `GET /stock?below_reorder=&drug_id=&category=` | pharmacist, admin, nurse, system |
| `GET /drugs?query=&drug_class=`, `GET /drugs/{id-or-code}` | doctor, pharmacist, nurse, admin, system |

## Rules
- **Safety checks**: deterministic rules run in code and are merged with the agent's warnings:
  allergy class (`drug_class == substance_class` → `high`, source `rule:allergy-class`), max daily dose
  (`medium`, `rule:max-daily-dose`), stock (`medium`, `rule:stock-level`). Agent warnings without a
  `source{doc_id,title}` are dropped (grounding rule) and counted in `dropped_ungrounded`. Pharmacy never reads
  the EMR DB: allergies are passed in by the caller (agent / pharmacist).
- **Dispense quantity** (`app.domain.dispense_quantity`): `ceil(dose / strength)` units per administration (when
  the dose unit equals the drug unit, else the dose is a unit count) × frequency per day (OD/QD=1, BD=2, TDS/TID=3,
  QID/QDS=4, `"3x/day"` → 3, unknown → 1) × days; `STAT` = one administration.
- **Stock** is decremented atomically with an optimistic `version` check. `StockBelowReorderLevel` +
  `sh.pharmacy.stock_low{category}` fire only when a dispense takes the level from above to at/below the reorder level.
- **Catalogue**: ~22 synthetic drugs + opening stock seeded at startup when empty. Drug ids are
  `uuid5(uuid5(NAMESPACE_URL,"https://smarthospital.local/drugs"), CODE)`; billing uses the same convention to
  price `MedicationDispensed` items (`DRUG-<code>` tariffs).

## Run / test
```bash
cd services/pharmacy
python -m uv run --all-packages uvicorn app.main:create_app --factory --port 8000
python -m uv run --all-packages pytest -q          # needs the test Postgres on localhost:55432
bash ../../scripts/new_migration.sh pharmacy "<message>"   # from repo root
```
