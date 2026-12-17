"""Request-scoped context (correlation id, caller role, patient_ref) via contextvars."""

from __future__ import annotations

import uuid
from contextvars import ContextVar

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)
user_role_var: ContextVar[str | None] = ContextVar("user_role", default=None)
patient_ref_var: ContextVar[str | None] = ContextVar("patient_ref", default=None)
auth_header_var: ContextVar[str | None] = ContextVar("auth_header", default=None)


def new_correlation_id() -> str:
    return f"c-{uuid.uuid4().hex[:12]}"


def get_correlation_id() -> str:
    cid = correlation_id_var.get()
    if cid is None:
        cid = new_correlation_id()
        correlation_id_var.set(cid)
    return cid
