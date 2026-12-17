"""Pure rules for notifications (NOT-1): templates, reminder times, retry backoff, payload hygiene."""

from __future__ import annotations

from datetime import datetime, timedelta

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

# code -> (channel, Jinja2 body). Bodies reference IDs and times only (no names, no clinical values).
TEMPLATES: dict[str, tuple[str, str]] = {
    "appt_confirmed": ("sms", "Appointment {{ appointment_id }} is confirmed for {{ slot_start }} (UTC)."),
    "appt_rescheduled": ("sms", "Appointment {{ appointment_id }} has moved to {{ slot_start }} (UTC)."),
    "appt_reminder_24h": ("sms", "Reminder: appointment {{ appointment_id }} is tomorrow at {{ slot_start }} (UTC)."),
    "appt_reminder_2h": ("sms", "Reminder: appointment {{ appointment_id }} starts at {{ slot_start }} (UTC)."),
    "appt_cancelled": ("sms", "Appointment {{ appointment_id }} has been cancelled."),
    "waitlist_offer": ("sms", "A slot at {{ slot_start }} (UTC) is available (offer {{ waitlist_id }}). "
                              "Reply before {{ offer_expires_at }} to accept."),
    "critical_lab_doctor": ("in_app", "CRITICAL lab value: order {{ order_id }}, test {{ test_code }} "
                                      "({{ flag }}). Alert {{ alert_id }} - acknowledge in the Lab service."),
    "result_ready": ("in_app", "Lab result ready for order {{ order_id }}{% if abnormal %} (abnormal){% endif %}."),
    "stock_low": ("in_app", "Stock low: drug {{ drug_id }} ({{ category }}) at {{ level }}, "
                            "reorder level {{ reorder_level }}."),
    "invoice_ready": ("email", "Invoice {{ invoice_id }} ({{ type }}) for {{ amount }} is ready."),
    "payment_received": ("email", "Payment {{ payment_id }} of {{ amount }} received for invoice {{ invoice_id }}."),
    "admission_notice": ("sms", "Admission {{ admission_id }} confirmed (ward {{ ward_code }}) at {{ admitted_at }}."),
    "discharge_instructions": ("email", "Discharge for admission {{ admission_id }} completed at "
                                        "{{ discharged_at }}. Your discharge instructions are in the patient portal."),
}

REMINDERS: tuple[tuple[str, timedelta], ...] = (("reminder_24h", timedelta(hours=24)),
                                                ("reminder_2h", timedelta(hours=2)))
BACKOFF_MINUTES = (1, 2, 4, 8, 16)
CHANNELS = ("sms", "email", "in_app")
PROVIDER_ERROR = "DEP_UNAVAILABLE"

# Keys that would indicate contact details / PII in a payload (payload = IDs and times only).
_FORBIDDEN_KEYS = {"name", "first_name", "last_name", "phone", "mobile", "email", "address", "dob",
                   "contact", "insurance_id", "note", "notes", "value", "text", "message"}

_env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)


def render(body: str, payload: dict) -> str:
    try:
        return _env.from_string(body).render(**payload)
    except Exception:  # missing variable or bad template -> deterministic fallback, still no PII
        return body


def reminder_schedule(slot_start: datetime, now: datetime) -> list[tuple[str, datetime]]:
    """(suffix, due_at) for reminders that are still in the future."""
    return [(name, slot_start - delta) for name, delta in REMINDERS if slot_start - delta > now]


def retry_delay(attempts: int, max_retries: int = len(BACKOFF_MINUTES)) -> timedelta | None:
    """Delay before the next attempt after ``attempts`` failed attempts; None = give up (failed)."""
    if attempts > max_retries:
        return None
    return timedelta(minutes=BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES)) - 1])


def check_payload(payload: dict) -> list[str]:
    """Return a list of problems: payloads may only carry flat IDs / times / numbers / flags."""
    problems = []
    for k, v in payload.items():
        if k.lower() in _FORBIDDEN_KEYS:
            problems.append(f"{k}: not allowed in payload")
        elif v is not None and not isinstance(v, str | int | float | bool):
            problems.append(f"{k}: must be a scalar")
        elif isinstance(v, str) and len(v) > 80:
            problems.append(f"{k}: too long")
    return problems


def mask(value: str | None) -> str | None:
    """Defensive masking for anything recorded by the mock provider."""
    if not value:
        return value
    if "@" in value:
        user, domain = value.split("@", 1)
        return (user[:1] + "***@" + domain) if "***" not in user else value
    if "*" in value:
        return value
    return "*" * max(0, len(value) - 3) + value[-3:]
