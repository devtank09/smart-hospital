"""MCP tool client (docs/05 §4, ADR-010).

    TOOL_SERVER: dict[tool_name, server_path]       every tool in the catalogue -> its MCP server
    McpToolClient(token, base_url=None).call(tool, **args) -> Any (parsed JSON)

Calls ``{base_url}/mcp/<server>/mcp`` over streamable HTTP with the caller's JWT, x-correlation-id and
traceparent. Tool errors raise ``sh_common.errors.AppError`` with the code embedded by the server as
``[CODE] message``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from opentelemetry.propagate import inject

from sh_common.context import get_correlation_id
from sh_common.errors import AppError, DependencyUnavailable, ValidationFailed
from sh_common.telemetry import tracer

log = logging.getLogger(__name__)

TOOL_SERVER: dict[str, str] = {
    # appointment
    "search_slots": "appointment", "book_appointment": "appointment", "reschedule": "appointment",
    "cancel": "appointment", "list_my_appointments": "appointment",
    # patient (lite)
    "get_patient_contact": "patient",
    # doctor
    "list_departments": "doctor",
    # emr
    "get_vitals": "emr", "get_allergies": "emr", "get_encounter": "emr", "get_orders": "emr",
    "create_triage_note": "emr", "save_summary_draft": "emr", "get_prescription": "emr",
    # lab
    "get_result": "lab", "get_reference_range": "lab", "get_results": "lab", "notify_doctor": "lab",
    "save_explanation_draft": "lab",
    # pharmacy
    "check_stock": "pharmacy", "get_drug": "pharmacy", "save_safety_check": "pharmacy",
    # billing
    "get_invoice": "billing", "get_charges": "billing", "precheck_claim": "billing",
    # ops
    "get_occupancy": "ops", "get_waiting_times": "ops", "get_stock_alerts": "ops", "query_metrics": "ops",
}

_CODE_RE = re.compile(r"\[([A-Z][A-Z0-9_]+)\]\s*(.*)", re.S)


def parse_tool_error(text: str) -> AppError:
    """Build an AppError from an MCP error text (``Error executing tool x: [CODE] message``)."""
    m = _CODE_RE.search(text or "")
    if m:
        return AppError(m.group(2).strip() or m.group(1), code=m.group(1))
    if "validation error" in (text or "").lower():
        return ValidationFailed("Invalid tool arguments")
    return AppError("Tool call failed", code="INTERNAL_ERROR")


def parse_tool_result(result: Any) -> Any:
    """Turn a CallToolResult into plain JSON data (structured content first, then text blocks)."""
    if getattr(result, "is_error", False):
        texts = [getattr(c, "text", "") for c in getattr(result, "content", []) or []]
        raise parse_tool_error(" ".join(t for t in texts if t))
    sc = getattr(result, "structured_content", None)
    if sc is not None:
        if isinstance(sc, dict) and set(sc) == {"result"}:
            return sc["result"]
        return sc
    texts = [getattr(c, "text", None) for c in getattr(result, "content", []) or []]
    texts = [t for t in texts if t is not None]
    if not texts:
        return None
    try:
        return json.loads(texts[0]) if len(texts) == 1 else [json.loads(t) for t in texts]
    except json.JSONDecodeError:
        return texts[0] if len(texts) == 1 else texts


class McpToolClient:
    """``interfaces.ToolClient`` over MCP streamable HTTP, bound to one caller token."""

    def __init__(self, token: str, base_url: str | None = None, timeout: float = 30.0,
                 http_client_factory: Any | None = None) -> None:
        from sh_agents.config import AgentSettings

        self.token = token
        self.base_url = (base_url or AgentSettings().mcp_base_url).rstrip("/")
        self.timeout = timeout
        self._factory = http_client_factory  # tests: callable(headers) -> httpx2.AsyncClient

    def url_for(self, tool: str) -> str:
        server = TOOL_SERVER.get(tool)
        if server is None:
            raise ValidationFailed(f"Unknown tool {tool}")
        return f"{self.base_url}/mcp/{server}/mcp"

    def _headers(self) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}", "x-correlation-id": get_correlation_id()}
        inject(h)
        return h

    async def call(self, tool: str, **args: Any) -> Any:
        import httpx2
        from mcp.client import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        url = self.url_for(tool)
        start = time.perf_counter()
        status = "ok"
        with tracer.start_as_current_span("tool.call") as span:
            span.set_attribute("tool", tool)
            try:
                headers = self._headers()
                http = (self._factory(headers) if self._factory else
                        create_mcp_http_client(headers=headers,
                                               timeout=httpx2.Timeout(self.timeout, read=self.timeout)))
                async with http, Client(streamable_http_client(url, http_client=http,
                                                               terminate_on_close=False),
                                        mode="legacy", cache=None,
                                        read_timeout_seconds=self.timeout) as client:
                    result = await client.call_tool(tool, args)
                return parse_tool_result(result)
            except AppError as e:
                status = "error"
                span.set_attribute("error.code", e.code)
                raise
            except Exception as e:  # transport failures, MCP protocol errors
                status = "error"
                span.set_attribute("error.code", "DEP_UNAVAILABLE")
                log.warning("tool.call_failed", extra={"tool": tool, "error_code": "DEP_UNAVAILABLE",
                                                       "kind": type(e).__name__})
                raise DependencyUnavailable("Tool server unavailable") from e
            finally:
                span.set_attribute("status", status)
                span.set_attribute("duration_ms", round((time.perf_counter() - start) * 1000, 1))
