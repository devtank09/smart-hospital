"""Pseudonymisation helpers (ADR-017)."""

from __future__ import annotations

import hashlib
import hmac
import os
import uuid

_key: bytes | None = None


def configure(key: str) -> None:
    global _key
    _key = key.encode()


def patient_ref(patient_id: str | uuid.UUID | None) -> str | None:
    """Return the keyed-hash pseudonymous reference used in events and telemetry."""
    if patient_id is None:
        return None
    key = _key or os.environ.get("PATIENT_REF_HMAC_KEY", "dev-only-change-me").encode()
    digest = hmac.new(key, str(patient_id).encode(), hashlib.sha256).hexdigest()
    return "p_" + digest[:12]


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return phone
    return "*" * max(0, len(phone) - 3) + phone[-3:]


def mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return email
    user, domain = email.split("@", 1)
    return user[:1] + "***@" + domain
