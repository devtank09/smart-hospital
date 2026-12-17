"""Pure patient rules: phone normalisation, duplicate key, MRN format, value hashing, views (PAT-1/PAT-2)."""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import date

CONSENT_TYPES = ("treatment", "data_processing", "ai_assistance", "reminders")
REQUIRED_CONSENTS = ("treatment", "data_processing")
CONTACT_FIELDS = ("phone", "email", "address", "preferred_language", "reminder_channel")
HASHED_HISTORY_FIELDS = ("phone", "email", "address")
MINIMAL_ROLES = ("lab_technician", "pharmacist", "billing_officer")
MINIMAL_FIELDS = ("id", "mrn", "first_name", "last_name", "dob", "sex")
INSURANCE_FIELDS = ("insurance_provider", "insurance_id")


def normalize_phone(raw: str, default_cc: str = "+91") -> str:
    """Best-effort E.164: strip separators, ``00`` → ``+``, add the default country code to bare numbers."""
    s = re.sub(r"[\s\-().]", "", raw or "")
    if s.startswith("00"):
        s = "+" + s[2:]
    if not s.startswith("+"):
        s = s.lstrip("0")
        s = default_cc + s
    digits = s[1:]
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        raise ValueError("invalid phone number")
    return "+" + digits


def norm_name(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def dedup_key(first: str, last: str, dob: date, phone_e164: str, key: str) -> str:
    canon = f"{norm_name(first)}|{norm_name(last)}|{dob.isoformat()}|{phone_e164}"
    return hmac.new(key.encode(), canon.encode(), hashlib.sha256).hexdigest()


def hash_value(value: str | None, key: str) -> str | None:
    if value is None:
        return None
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()


def format_mrn(n: int) -> str:
    return f"MRN-{n:06d}"


def view_for(role: str, requested: str) -> str:
    """The view is enforced by role, not by the parameter."""
    return "minimal" if role in MINIMAL_ROLES else requested


def project(full: dict, view: str, role: str) -> dict:
    if view != "minimal":
        return full
    keys = MINIMAL_FIELDS + (INSURANCE_FIELDS if role == "billing_officer" else ())
    return {k: full[k] for k in keys} | {"view": "minimal"}
