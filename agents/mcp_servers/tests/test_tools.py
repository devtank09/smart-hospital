"""MCP tool servers (docs/05 §4): JWT forwarding, confirmation rule, idempotency, query allow-list."""

import httpx
import pytest

from app import kql
from sh_common.errors import AppError


async def test_health(mcp_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mcp_app), base_url="http://t") as c:
        assert (await c.get("/health")).json()["status"] == "ok"


async def test_token_and_correlation_forwarded(backend, tool_client):
    backend.routes[("GET", "/v1/departments")] = (200, [{"code": "DERM", "name": "Dermatology"}])
    out = await tool_client("tok-abc").call("list_departments")
    assert out == {"items": [{"code": "DERM", "name": "Dermatology"}]}
    req = backend.requests[-1]
    assert req.headers["authorization"] == "Bearer tok-abc"
    assert req.headers.get("x-correlation-id")


async def test_search_slots_filters_part_of_day(backend, tool_client):
    backend.routes[("GET", "/v1/appointments/slots")] = (200, [
        {"slot_start": "2026-12-18T09:00:00", "doctor_id": "d1"},
        {"slot_start": "2026-12-18T14:00:00", "doctor_id": "d1"}])
    out = await tool_client().call("search_slots", department="DERM", date="2026-12-18", part_of_day="morning")
    assert [s["slot_start"] for s in out["items"]] == ["2026-12-18T09:00:00"]
    assert backend.requests[-1].url.params["department"] == "DERM"


@pytest.mark.parametrize("tool,args", [
    ("book_appointment", {"slot_start": "2026-12-18T09:00:00", "doctor_id": "d1", "patient_id": "p1"}),
    ("reschedule", {"appointment_id": "a1", "new_slot_start": "2026-12-19T09:00:00"}),
    ("cancel", {"appointment_id": "a1"}),
])
async def test_write_tools_reject_without_confirmation(backend, tool_client, tool, args):
    with pytest.raises(AppError) as ei:
        await tool_client().call(tool, confirmed=False, **args)
    assert ei.value.code == "VALIDATION_ERROR" and "confirmation" in ei.value.message.lower()
    assert backend.requests == []  # never reached the service


async def test_book_appointment_confirmed_uses_idempotency_key(backend, tool_client):
    backend.routes[("POST", "/v1/appointments")] = (201, {"id": "a1", "status": "booked"})
    out = await tool_client().call("book_appointment", slot_start="2026-12-18T09:00:00", doctor_id="d1",
                                   patient_id="p1", confirmed=True, thread_id="t1")
    assert out["id"] == "a1"
    req = backend.requests[-1]
    assert req.headers["idempotency-key"] == "t1:d1:2026-12-18T09:00:00"
    assert b'"channel":"agent"' in req.content.replace(b" ", b"")


async def test_notify_doctor_idempotency(backend, tool_client):
    await tool_client().call("notify_doctor", alert_id="al1", doctor_id="doc1", idempotency_key="critical:e1")
    req = backend.requests[-1]
    assert req.url.path == "/v1/notifications" and req.headers["idempotency-key"] == "critical:e1"


async def test_service_error_code_propagates(backend, tool_client):
    backend.routes[("GET", "/v1/invoices/i1")] = (403, {"error": {"code": "AUTH_FORBIDDEN", "message": "no"}})
    with pytest.raises(AppError) as ei:
        await tool_client().call("get_invoice", invoice_id="i1")
    assert ei.value.code == "AUTH_FORBIDDEN"


async def test_query_metrics_allow_list(backend, tool_client, monkeypatch):
    monkeypatch.delenv("LOG_ANALYTICS_WORKSPACE_ID", raising=False)
    with pytest.raises(AppError) as ei:
        await tool_client().call("query_metrics", query_id="AppRequests | take 10", timespan="P1D")
    assert ei.value.code == "VALIDATION_ERROR"
    with pytest.raises(AppError):
        await tool_client().call("query_metrics", query_id="appointments_booked", timespan="1 day; drop")
    out = await tool_client().call("query_metrics", query_id="appointments_booked", timespan="P1D")
    assert out["error"] == "metrics unavailable"


async def test_kql_named_query_runs_only_allow_listed_text(monkeypatch):
    monkeypatch.setenv("LOG_ANALYTICS_WORKSPACE_ID", "ws-1")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"tables": [{"columns": [{"name": "value"}], "rows": [[42]]}]})

    out = await kql.run_named_query("appointments_booked", "P1D", transport=httpx.MockTransport(handler),
                                    token="la-token")
    assert out["rows"] == [{"value": 42}] and out["source"] == "kql:appointments_booked"
    assert seen["body"]["query"] == kql.QUERIES["appointments_booked"] and seen["auth"] == "Bearer la-token"


async def test_missing_token_rejected(backend, tool_client):
    with pytest.raises(AppError) as ei:
        await tool_client("").call("list_departments")
    assert ei.value.code in ("AUTH_INVALID",)
