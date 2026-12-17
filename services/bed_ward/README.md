# bed-ward-service (BED-1)

Owns wards, beds and admissions (docs/03 §9). Produces `PatientAdmitted`, `PatientTransferred`,
`PatientDischarged`, `AdmissionCancelled` on `bed-events` via the outbox. Consumes nothing.

- Seeds 6 wards / 300 beds on first start (GEN-A 80, GEN-B 80, ICU 30, PVT 40, PED 40, EMR-OBS 30;
  EMR-OBS is typed `general` so billing's `BED-<type>-DAY` tariffs apply).
- One active admission per bed and per patient: partial unique indexes + `SELECT … FOR UPDATE` on the bed
  (concurrent admissions to one bed → one 201, one 409 `DB_CONFLICT`).
- Discharge → bed `cleaning`, `bed_days = max(1, ceil(days))`. Cancel only within 2 h → bed `free`.
- `GET /v1/occupancy` computes live; the gauge `sh.beds.occupancy_ratio{ward}` reads a snapshot refreshed
  every `OCCUPANCY_REFRESH_SECONDS` (default 30).

Run: `uvicorn app.main:create_app --factory` · Tests: `python -m uv run --all-packages pytest -q`
