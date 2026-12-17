"""Per-request context + backend calls shared by every MCP tool.

- ``RequestHeadersMiddleware`` (pure ASGI) stores the incoming headers in a contextvar so tools can forward
  the caller's JWT, x-correlation-id and traceparent.
- ``call_service`` performs the backend REST call with ``sh_common.http.ServiceClient`` inside a ``tool.call``
  span and maps service errors to MCP tool errors ``[CODE] message`` (parsed back by sh_agents.tools).
"""

from __future__ import annotations

import logging
import os
import time
from contextvars import ContextVar
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from opentelemetry import propagate

from sh_common.errors import AppError
from sh_common.http import ServiceClient
from sh_common.telemetry import tracer

log = logging.getLogger("mcp_servers")

request_headers_var: ContextVar[dict[str, str] | None] = ContextVar("mcp_request_headers", default=None)

SERVICE_URL_ENV = {
    "appointment": ("APPOINTMENT_URL", "http://appointment-service:8000"),
    "patient": ("PATIENT_URL", "http://patient-service:8000"),
    "doctor_staff": ("DOCTOR_STAFF_URL", "http://doctor-staff-service:8000"),
    "emr": ("EMR_URL", "http://emr-service:8000"),
    "lab": ("LAB_URL", "http://lab-service:8000"),
    "pharmacy": ("PHARMACY_URL", "http://pharmacy-service:8000"),
    "billing": ("BILLING_URL", "http://billing-service:8000"),
    "bed_ward": ("BED_WARD_URL", "http://bed-ward-service:8000"),
    "notification": ("NOTIFICATION_URL", "http://notification-service:8000"),
}
_clients: dict[str, ServiceClient] = {}


def get_client(service: str) -> ServiceClient:
    if service not in _clients:
        env, default = SERVICE_URL_ENV[service]
        _clients[service] = ServiceClient(os.environ.get(env, default), f"{service}-service")
    return _clients[service]


def set_client(service: str, client: ServiceClient) -> None:
    """Test hook: replace the ServiceClient for a backend."""
    _clients[service] = client


async def close_clients() -> None:
    for c in list(_clients.values()):
        await c.aclose()
    _clients.clear()


class RequestHeadersMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        token = request_headers_var.set(headers)
        try:
            await self.app(scope, receive, send)
        finally:
            request_headers_var.reset(token)


def tool_error(code: str, message: str) -> ToolError:
    return ToolError(f"[{code}] {message}")


def caller_token() -> str:
    auth = (request_headers_var.get() or {}).get("authorization", "").strip()
    token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        raise tool_error("AUTH_INVALID", "Missing caller token")
    return token


def as_result(value: Any) -> dict[str, Any]:
    """MCP tools always return a JSON object (lists are wrapped as {"items": [...]})."""
    if value is None:
        return {"ok": True}
    if isinstance(value, dict):
        return value
    return {"items": value}


async def call_service(tool: str, service: str, method: str, path: str, *, params: dict | None = None,
                       json: Any = None, idempotency_key: str | None = None) -> Any:
    headers = request_headers_var.get() or {}
    token = caller_token()
    extra = {"x-correlation-id": headers["x-correlation-id"]} if headers.get("x-correlation-id") else None
    start = time.perf_counter()
    status = "ok"
    with tracer.start_as_current_span("tool.call", context=propagate.extract(headers)) as span:
        span.set_attribute("tool", tool)
        try:
            params = {k: v for k, v in (params or {}).items() if v is not None} or None
            return await get_client(service).request(method, path, token=token, params=params, json=json,
                                                     headers=extra, idempotency_key=idempotency_key)
        except AppError as e:
            status = "error"
            span.set_attribute("error.code", e.code)
            log.info("tool.call_failed", extra={"tool": tool, "error_code": e.code})
            raise tool_error(e.code, e.message) from e
        finally:
            span.set_attribute("status", status)
            span.set_attribute("duration_ms", round((time.perf_counter() - start) * 1000, 1))


def record_local(tool: str, status: str, start: float) -> None:
    """tool.call span for tools that do not hit a service (e.g. rejected before the call, query_metrics)."""
    with tracer.start_as_current_span("tool.call") as span:
        span.set_attribute("tool", tool)
        span.set_attribute("status", status)
        span.set_attribute("duration_ms", round((time.perf_counter() - start) * 1000, 1))
