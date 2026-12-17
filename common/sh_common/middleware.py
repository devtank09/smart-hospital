"""Correlation-id middleware (pure ASGI) — docs/07 §6."""

from __future__ import annotations

import logging
import time

from opentelemetry import trace

from sh_common.context import (
    auth_header_var,
    correlation_id_var,
    new_correlation_id,
    patient_ref_var,
    user_role_var,
)

log = logging.getLogger("sh.request")


class CorrelationIdMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        cid = headers.get("x-correlation-id") or new_correlation_id()
        tokens = [correlation_id_var.set(cid), auth_header_var.set(headers.get("authorization")),
                  user_role_var.set(None), patient_ref_var.set(None)]
        span = trace.get_current_span()
        if span and span.is_recording():
            span.set_attribute("correlation_id", cid)
        start = time.perf_counter()
        status_holder = {"status": 500}

        async def _send(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(b"x-correlation-id", cid.encode())]
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            path = scope.get("path", "")
            if path not in ("/health", "/ready"):
                log.info("http.request", extra={
                    "operation": f"{scope.get('method')} {path}",
                    "status": status_holder["status"],
                    "duration_ms": round((time.perf_counter() - start) * 1000, 1)})
            for var, tok in zip((correlation_id_var, auth_header_var, user_role_var, patient_ref_var),
                                tokens, strict=True):
                var.reset(tok)
