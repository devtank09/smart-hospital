# emr-service

Clinical records (docs/03 §5): charts, allergies, encounters, vitals, notes with append-only amendment
history, diagnoses, lab orders, prescriptions, triage notes and AI summary drafts (doctor approval).

- Produces (outbox → `emr-events`): `LabOrdered`, `PrescriptionIssued`, `EncounterClosed`.
- Consumes: `PatientRegistered`, `PatientCheckedIn`, `LabResultReady`, `MedicationDispensed`,
  `PatientAdmitted`, `PatientDischarged`, `AdmissionCancelled`.
- `GET /v1/encounters/{id}` returns one composite object, allergies first; patients get a summary-only view.
- Run: `uvicorn app.main:create_app --factory` · Tests: `python -m uv run --all-packages pytest -q`
  (test Postgres on localhost:55432) · Migration: `bash scripts/new_migration.sh emr "<msg>"`.
