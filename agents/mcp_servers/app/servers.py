"""MCP servers and tools (docs/05 §4). Every tool forwards the caller's JWT to the owning service,
emits a ``tool.call`` span and returns a JSON object. Write tools that change bookings require
``confirmed=True``."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

from app import kql
from app.runtime import as_result, call_service, caller_token, record_local, tool_error
from sh_common.errors import NotFound

CONFIRMATION_REQUIRED = "Patient confirmation required"


class SummaryStatement(BaseModel):
    text: str
    source_ref: str


class SafetyWarning(BaseModel):
    type: str
    severity: str
    message: str
    source: str = ""


def _require_confirmation(tool: str, confirmed: bool) -> None:
    if not confirmed:
        record_local(tool, "rejected", time.perf_counter())
        raise tool_error("VALIDATION_ERROR", CONFIRMATION_REQUIRED)


def _items(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "slots", "results"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def _part_of_day(slot: dict, part: str) -> bool:
    raw = slot.get("slot_start") or slot.get("start") or ""
    try:
        hour = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).hour
    except ValueError:
        return True
    return {"morning": hour < 12, "afternoon": 12 <= hour < 17, "evening": hour >= 17}[part]


# ---------------------------------------------------------------- appointment
appointment = MCPServer("appointment", instructions="Search, book, reschedule and cancel OPD appointments.")


@appointment.tool()
async def search_slots(department: str, date: str,
                       part_of_day: Literal["morning", "afternoon", "evening"] | None = None) -> dict:
    """Free appointment slots for a department code (e.g. DERM) on a date (YYYY-MM-DD)."""
    res = await call_service("search_slots", "appointment", "GET", "/v1/appointments/slots",
                             params={"department": department, "date": date})
    if part_of_day:
        slots = [s for s in _items(res) if isinstance(s, dict) and _part_of_day(s, part_of_day)]
        return {"items": slots}
    return as_result(res)


@appointment.tool()
async def book_appointment(slot_start: str, doctor_id: str, patient_id: str, confirmed: bool = False,
                           thread_id: str = "") -> dict:
    """Book a slot. Rejected unless the patient explicitly confirmed (confirmed=true)."""
    _require_confirmation("book_appointment", confirmed)
    key = f"{thread_id or patient_id}:{doctor_id}:{slot_start}"
    return as_result(await call_service(
        "book_appointment", "appointment", "POST", "/v1/appointments", idempotency_key=key,
        json={"patient_id": patient_id, "doctor_id": doctor_id, "slot_start": slot_start, "channel": "agent"}))


@appointment.tool()
async def reschedule(appointment_id: str, new_slot_start: str, confirmed: bool = False,
                     doctor_id: str | None = None) -> dict:
    """Move an appointment to a new slot. Rejected unless confirmed=true."""
    _require_confirmation("reschedule", confirmed)
    current = await call_service("reschedule", "appointment", "GET", f"/v1/appointments/{appointment_id}")
    body: dict = {"slot_start": new_slot_start}
    if doctor_id:
        body["doctor_id"] = doctor_id
    if isinstance(current, dict) and "version" in current:
        body["version"] = current["version"]
    return as_result(await call_service("reschedule", "appointment", "PUT", f"/v1/appointments/{appointment_id}",
                                        json=body))


@appointment.tool()
async def cancel(appointment_id: str, confirmed: bool = False) -> dict:
    """Cancel an appointment. Rejected unless confirmed=true."""
    _require_confirmation("cancel", confirmed)
    return as_result(await call_service("cancel", "appointment", "POST",
                                        f"/v1/appointments/{appointment_id}/cancel", json={}))


@appointment.tool()
async def list_my_appointments(patient_id: str) -> dict:
    """Appointments of a patient (patients only see their own; enforced by the service)."""
    return as_result(await call_service("list_my_appointments", "appointment", "GET", "/v1/appointments",
                                        params={"patient_id": patient_id}))


# ---------------------------------------------------------------- patient (lite)
patient = MCPServer("patient", instructions="Masked patient contact preferences.")


@patient.tool()
async def get_patient_contact(patient_id: str) -> dict:
    """Preferred channel, language and MASKED contact of a patient."""
    return as_result(await call_service("get_patient_contact", "patient", "GET",
                                        f"/v1/patients/{patient_id}/contact"))


# ---------------------------------------------------------------- doctor
doctor = MCPServer("doctor", instructions="Hospital departments.")


@doctor.tool()
async def list_departments() -> dict:
    """All hospital departments (code, name, description)."""
    return as_result(await call_service("list_departments", "doctor_staff", "GET", "/v1/departments"))


# ---------------------------------------------------------------- emr
emr = MCPServer("emr", instructions="Clinical record reads and AI drafts (never final clinical data).")


@emr.tool()
async def get_encounter(encounter_id: str) -> dict:
    """Encounter details (allergies first)."""
    return as_result(await call_service("get_encounter", "emr", "GET", f"/v1/encounters/{encounter_id}"))


@emr.tool()
async def get_vitals(encounter_id: str, patient_id: str | None = None) -> dict:
    """Vital signs recorded for an encounter."""
    if not patient_id:
        enc = await call_service("get_vitals", "emr", "GET", f"/v1/encounters/{encounter_id}")
        patient_id = (enc or {}).get("patient_id") if isinstance(enc, dict) else None
        if not patient_id:
            raise tool_error("NOT_FOUND", "Encounter not found")
    res = await call_service("get_vitals", "emr", "GET", f"/v1/patients/{patient_id}/vitals")
    items = _items(res)
    scoped = [v for v in items if isinstance(v, dict) and str(v.get("encounter_id", encounter_id)) == encounter_id]
    return {"items": scoped}


@emr.tool()
async def get_allergies(patient_id: str) -> dict:
    """Recorded allergies of a patient."""
    return as_result(await call_service("get_allergies", "emr", "GET", f"/v1/patients/{patient_id}/allergies"))


@emr.tool()
async def get_orders(encounter_id: str) -> dict:
    """Lab orders of an encounter."""
    try:
        return as_result(await call_service("get_orders", "emr", "GET", f"/v1/encounters/{encounter_id}/orders"))
    except Exception as e:  # fallback: orders embedded in the encounter
        if "[NOT_FOUND]" not in str(e) and not isinstance(e.__cause__, NotFound):
            raise
        enc = await call_service("get_orders", "emr", "GET", f"/v1/encounters/{encounter_id}")
        return {"items": (enc or {}).get("orders", []) if isinstance(enc, dict) else []}


@emr.tool()
async def create_triage_note(encounter_id: str, urgency: Literal["emergency", "urgent", "standard", "non_urgent"],
                             department_code: str, reasons: list[str] | None = None,
                             red_flags: list[str] | None = None) -> dict:
    """Store an AI-generated (advisory, L1) triage note on an encounter."""
    return as_result(await call_service(
        "create_triage_note", "emr", "POST", f"/v1/encounters/{encounter_id}/triage-notes",
        json={"urgency": urgency, "department_code": department_code, "reasons": reasons or [], "red_flags": red_flags or [],
              "ai_generated": True}))


@emr.tool()
async def save_summary_draft(encounter_id: str, kind: Literal["encounter", "discharge"],
                             statements: list[SummaryStatement]) -> dict:
    """Save a DRAFT summary (every statement carries a source_ref); a doctor must approve it."""
    stmts = [s.model_dump() for s in statements]
    return as_result(await call_service(
        "save_summary_draft", "emr", "POST", f"/v1/encounters/{encounter_id}/summaries",
        json={"kind": kind, "content": {"statements": stmts}, "statements": stmts, "ai_generated": True}))


@emr.tool()
async def get_prescription(prescription_id: str) -> dict:
    """Prescription with its items."""
    return as_result(await call_service("get_prescription", "emr", "GET", f"/v1/prescriptions/{prescription_id}"))


# ---------------------------------------------------------------- lab
lab = MCPServer("lab", instructions="Lab results, reference ranges, critical alerts and explanation drafts.")


@lab.tool()
async def get_result(order_id: str) -> dict:
    """Results of a lab order with flags."""
    return as_result(await call_service("get_result", "lab", "GET", f"/v1/lab/results/{order_id}"))


@lab.tool()
async def get_reference_range(test_code: str) -> dict:
    """Reference and critical ranges of a test code (e.g. HB, K)."""
    return as_result(await call_service("get_reference_range", "lab", "GET", f"/v1/lab/reference-ranges/{test_code}"))


@lab.tool()
async def get_results(encounter_id: str) -> dict:
    """All lab results of an encounter."""
    return as_result(await call_service("get_results", "lab", "GET", "/v1/lab/results",
                                        params={"encounter_id": encounter_id}))


@lab.tool()
async def notify_doctor(alert_id: str, doctor_id: str, idempotency_key: str) -> dict:
    """L3: in-app critical-value alert to the ordering doctor (idempotent, e.g. critical:<event_id>)."""
    return as_result(await call_service(
        "notify_doctor", "notification", "POST", "/v1/notifications", idempotency_key=idempotency_key,
        json={"idempotency_key": idempotency_key, "recipient_type": "staff", "recipient_id": doctor_id,
              "channel": "in_app", "template_code": "critical_lab_doctor", "payload": {"alert_id": alert_id}}))


@lab.tool()
async def save_explanation_draft(order_id: str, text: str) -> dict:
    """Save a DRAFT patient-friendly explanation; a doctor must release it."""
    return as_result(await call_service("save_explanation_draft", "lab", "POST",
                                        f"/v1/lab/orders/{order_id}/explanations",
                                        json={"text": text, "ai_generated": True}))


# ---------------------------------------------------------------- pharmacy
pharmacy = MCPServer("pharmacy", instructions="Drug data, stock and advisory safety checks.")


@pharmacy.tool()
async def check_stock(drug_id: str) -> dict:
    """Stock level of a drug."""
    res = await call_service("check_stock", "pharmacy", "GET", "/v1/stock", params={"drug_id": drug_id})
    items = _items(res)
    if items:
        return {"items": [s for s in items if not isinstance(s, dict) or str(s.get("drug_id", drug_id)) == drug_id]}
    return as_result(res)


@pharmacy.tool()
async def get_drug(drug_id: str) -> dict:
    """Drug master data (generic name, class, strength, max daily dose if known)."""
    return as_result(await call_service("get_drug", "pharmacy", "GET", f"/v1/drugs/{drug_id}"))


@pharmacy.tool()
async def save_safety_check(prescription_id: str, warnings: list[SafetyWarning]) -> dict:
    """Store advisory (L1) safety warnings; the pharmacist decides."""
    return as_result(await call_service(
        "save_safety_check", "pharmacy", "POST", f"/v1/pharmacy/queue/{prescription_id}/safety-checks",
        json={"warnings": [w.model_dump() for w in warnings], "ai_generated": True}))


# ---------------------------------------------------------------- billing
billing = MCPServer("billing", instructions="Invoices, charges and deterministic claim pre-checks.")


@billing.tool()
async def get_invoice(invoice_id: str) -> dict:
    """Itemised invoice."""
    return as_result(await call_service("get_invoice", "billing", "GET", f"/v1/invoices/{invoice_id}"))


@billing.tool()
async def get_charges(account_id: str) -> dict:
    """Charges posted to a billing account."""
    return as_result(await call_service("get_charges", "billing", "GET", f"/v1/accounts/{account_id}/charges"))


@billing.tool()
async def precheck_claim(invoice_id: str) -> dict:
    """Deterministic claim pre-check findings for an invoice."""
    return as_result(await call_service("precheck_claim", "billing", "POST", "/v1/claims/precheck",
                                        json={"invoice_id": invoice_id}))


# ---------------------------------------------------------------- ops
ops = MCPServer("ops", instructions="Aggregated operational figures (no patient data).")


@ops.tool()
async def get_occupancy() -> dict:
    """Bed occupancy per ward."""
    return as_result(await call_service("get_occupancy", "bed_ward", "GET", "/v1/occupancy"))


@ops.tool()
async def get_waiting_times(date: str) -> dict:
    """OPD wait times and no-show rate by department for a date (YYYY-MM-DD)."""
    return as_result(await call_service("get_waiting_times", "appointment", "GET", "/v1/stats/waits",
                                        params={"date": date}))


@ops.tool()
async def get_stock_alerts() -> dict:
    """Drugs at or below reorder level."""
    return as_result(await call_service("get_stock_alerts", "pharmacy", "GET", "/v1/stock",
                                        params={"below_reorder": "true"}))


@ops.tool()
async def query_metrics(query_id: str, timespan: str = "P1D") -> dict:
    """Run a NAMED Log Analytics query (allow-list only, see kql.QUERIES); timespan ISO-8601 e.g. P1D, PT6H."""
    start = time.perf_counter()
    caller_token()  # authenticated callers only
    if query_id not in kql.QUERIES:
        record_local("query_metrics", "rejected", start)
        raise tool_error("VALIDATION_ERROR", f"Unknown query_id; allowed: {', '.join(sorted(kql.QUERIES))}")
    if not kql.TIMESPAN_RE.match(timespan):
        record_local("query_metrics", "rejected", start)
        raise tool_error("VALIDATION_ERROR", "Invalid timespan")
    result = await kql.run_named_query(query_id, timespan)
    record_local("query_metrics", "error" if "error" in result else "ok", start)
    return result


SERVERS: dict[str, MCPServer] = {"appointment": appointment, "patient": patient, "doctor": doctor, "emr": emr,
                                 "lab": lab, "pharmacy": pharmacy, "billing": billing, "ops": ops}
