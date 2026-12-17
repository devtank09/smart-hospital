"""Structured JSON logging (docs/07-observability-spec.md §5).

Usage: ``log = get_logger(__name__); log.info("appointment.booked", extra={"operation": ..., "status": 201})``
The message string is the short dotted *event* name. Pass only identifiers in ``extra``; fields in
PII_DENYLIST are dropped as a safety net.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

from opentelemetry import trace

from sh_common.context import correlation_id_var, patient_ref_var, user_role_var

PII_DENYLIST = {
    "name", "first_name", "last_name", "full_name", "phone", "email", "address", "dob",
    "insurance_id", "note", "text", "prompt", "completion", "value", "password", "body",
}
ALLOWED_EXTRA = {
    "operation", "duration_ms", "status", "error_code", "audit", "event_type", "event_id",
    "delivery_count", "agent", "tool", "rule", "result", "resource_type", "resource_id", "action",
    "outcome", "purpose", "patient_ref", "user_role", "reason", "topic", "count", "deployment",
    "intent", "approval_id", "attempts", "target", "state", "department", "test_group", "ward",
    "source_ip", "actor_role", "ai_agent", "kind", "path", "method", "client_ip",
    # opaque identifiers (UUIDs/codes, never PII)
    "appointment_id", "encounter_id", "order_id", "alert_id", "prescription_id", "invoice_id", "claim_id",
    "admission_id", "bed_id", "notification_id", "template_code", "account_id", "drug_id", "summary_id",
    "thread_id", "conversation_id",
}

_service_name = "unknown-service"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "service": _service_name,
            "event": record.getMessage(),
            "logger": record.name,
        }
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        if ctx and ctx.is_valid:
            out["trace_id"] = format(ctx.trace_id, "032x")
            out["span_id"] = format(ctx.span_id, "016x")
        cid = correlation_id_var.get()
        if cid:
            out["correlation_id"] = cid
        role = user_role_var.get()
        if role:
            out["user_role"] = role
        pref = patient_ref_var.get()
        if pref:
            out["patient_ref"] = pref
        for key, val in record.__dict__.items():
            if key in ALLOWED_EXTRA and key not in PII_DENYLIST:
                out[key] = val
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def setup_logging(service_name: str, level: str = "INFO") -> None:
    global _service_name
    _service_name = service_name
    root = logging.getLogger()
    root.setLevel(level.upper())
    for h in list(root.handlers):
        if getattr(h, "_sh_json", False):
            root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler._sh_json = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    # quiet noisy libraries
    for noisy in ("uvicorn.access", "azure", "httpx", "httpcore", "sqlalchemy.engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
