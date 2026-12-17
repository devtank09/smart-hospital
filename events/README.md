# Event catalogue

Generated from `common/sh_common/events.py` (single source of truth) by `scripts/export_event_schemas.py`. Envelope: [schemas/_envelope.v1.json](schemas/_envelope.v1.json). Rules and subscriptions: [docs/04-events-spec.md](../docs/04-events-spec.md).

| Event | Topic | Schema |
|---|---|---|
| AdmissionCancelled | `bed-events` | [schemas/AdmissionCancelled.v1.json](schemas/AdmissionCancelled.v1.json) |
| AppointmentBooked | `appointment-events` | [schemas/AppointmentBooked.v1.json](schemas/AppointmentBooked.v1.json) |
| AppointmentCancelled | `appointment-events` | [schemas/AppointmentCancelled.v1.json](schemas/AppointmentCancelled.v1.json) |
| AppointmentNoShow | `appointment-events` | [schemas/AppointmentNoShow.v1.json](schemas/AppointmentNoShow.v1.json) |
| AppointmentRescheduled | `appointment-events` | [schemas/AppointmentRescheduled.v1.json](schemas/AppointmentRescheduled.v1.json) |
| CriticalLabValueDetected | `lab-events` | [schemas/CriticalLabValueDetected.v1.json](schemas/CriticalLabValueDetected.v1.json) |
| EncounterClosed | `emr-events` | [schemas/EncounterClosed.v1.json](schemas/EncounterClosed.v1.json) |
| InvoiceGenerated | `billing-events` | [schemas/InvoiceGenerated.v1.json](schemas/InvoiceGenerated.v1.json) |
| LabOrdered | `emr-events` | [schemas/LabOrdered.v1.json](schemas/LabOrdered.v1.json) |
| LabResultReady | `lab-events` | [schemas/LabResultReady.v1.json](schemas/LabResultReady.v1.json) |
| MedicationDispensed | `pharmacy-events` | [schemas/MedicationDispensed.v1.json](schemas/MedicationDispensed.v1.json) |
| PatientAdmitted | `bed-events` | [schemas/PatientAdmitted.v1.json](schemas/PatientAdmitted.v1.json) |
| PatientCheckedIn | `appointment-events` | [schemas/PatientCheckedIn.v1.json](schemas/PatientCheckedIn.v1.json) |
| PatientDischarged | `bed-events` | [schemas/PatientDischarged.v1.json](schemas/PatientDischarged.v1.json) |
| PatientRegistered | `patient-events` | [schemas/PatientRegistered.v1.json](schemas/PatientRegistered.v1.json) |
| PatientTransferred | `bed-events` | [schemas/PatientTransferred.v1.json](schemas/PatientTransferred.v1.json) |
| PaymentReceived | `billing-events` | [schemas/PaymentReceived.v1.json](schemas/PaymentReceived.v1.json) |
| PrescriptionIssued | `emr-events` | [schemas/PrescriptionIssued.v1.json](schemas/PrescriptionIssued.v1.json) |
| StockBelowReorderLevel | `pharmacy-events` | [schemas/StockBelowReorderLevel.v1.json](schemas/StockBelowReorderLevel.v1.json) |
| WaitlistSlotOffered | `appointment-events` | [schemas/WaitlistSlotOffered.v1.json](schemas/WaitlistSlotOffered.v1.json) |
