# appointment-service

Owns appointments and the waiting list (docs/03 §4, ADR-019). Slot *definitions* come from
doctor-staff (`GET /v1/slots`, caller token forwarded, 60 s in-process cache, timeout + circuit breaker via
`sh_common.http.ServiceClient`); this service owns *bookings*. Double booking is prevented by the partial
unique index `uq_appointments_doctor_slot_active` -> `409 DB_CONFLICT`.

| Endpoint | Roles |
|---|---|
| `GET /v1/appointments/slots?department=&doctor_id=&date=` | patient, receptionist, system |
| `POST /v1/appointments` (`Idempotency-Key`, 24 h) | patient (own), receptionist, system |
| `GET /v1/appointments/{id}` · `GET /v1/appointments?patient_id=&doctor_id=&date=&status=&page=&page_size=` | patient (own), staff, system |
| `PUT /v1/appointments/{id}` `{slot_start, doctor_id?, version}` | patient (own), receptionist |
| `POST /v1/appointments/{id}/cancel` -> offers slot to waiting list (30 min) | patient (own), receptionist, system |
| `POST /v1/appointments/{id}/checkin` · `POST /v1/appointments/walk-in` | receptionist |
| `POST /v1/appointments/{id}/start` (records `sh.opd.wait_ms`) | doctor |
| `POST /v1/appointments/{id}/no-show` | receptionist, system |
| `POST /v1/waiting-list` · `GET /v1/waiting-list` · `POST /v1/waiting-list/{id}/accept` | patient (own), receptionist |
| `GET /v1/stats/waits?date=` (aggregates only) | admin, system |

Events (outbox): `AppointmentBooked`, `AppointmentRescheduled`, `AppointmentCancelled`, `PatientCheckedIn`,
`WaitlistSlotOffered`, `AppointmentNoShow`. Consumes none. A background loop (ADR-023, `SKIP LOCKED`) expires
waiting-list offers, re-offers the slot, and purges idempotency keys older than 24 h.

Config: `DOCTOR_STAFF_URL` (default `http://doctor-staff-service:8000`), `MAINTENANCE_INTERVAL_SECONDS`.

```bash
cd services/appointment && python -m uv run --all-packages pytest -q   # needs test Postgres on :55432
```
Load test: `tests/load/booking.js` (k6).
