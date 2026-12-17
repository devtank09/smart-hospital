"""query_metrics backend: a FIXED allow-list of named KQL queries (no free-form KQL) run against the
Log Analytics Query API with managed identity (docs/05 §4)."""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import httpx

log = logging.getLogger("mcp_servers")

LA_SCOPE = "https://api.loganalytics.io/.default"
LA_URL = "https://api.loganalytics.io/v1/workspaces/{workspace}/query"
TIMESPAN_RE = re.compile(r"^P(?=\d|T\d)(?:\d+[DW])?(?:T(?:\d+H)?(?:\d+M)?)?$")

# Named queries only. Metric names per docs/07 §3 (workspace-based App Insights tables).
QUERIES: dict[str, str] = {
    "appointments_booked": 'AppMetrics | where Name == "sh.appointments.booked" | summarize value = sum(Sum)',
    "noshow_count": 'AppMetrics | where Name == "sh.appointments.noshow" | summarize value = sum(Sum)',
    "opd_wait_avg_ms": 'AppMetrics | where Name == "sh.opd.wait_ms" '
                       '| summarize value = round(sum(Sum) / sum(ItemCount), 1)',
    "lab_critical_alerts": 'AppMetrics | where Name == "sh.lab.critical_alerts" '
                           '| summarize value = sum(Sum) by status = tostring(Properties["status"])',
    "agent_runs_by_status": 'AppMetrics | where Name == "sh.agent.runs" '
                            '| summarize value = sum(Sum) by agent = tostring(Properties["agent"]), '
                            'status = tostring(Properties["status"])',
    "guardrail_blocks": 'AppMetrics | where Name == "sh.agent.guardrail_blocks" '
                        '| summarize value = sum(Sum) by rule = tostring(Properties["rule"])',
    "llm_tokens_by_agent": 'AppMetrics | where Name == "sh.llm.tokens" '
                           '| summarize value = sum(Sum) by agent = tostring(Properties["agent"])',
    "error_rate_by_service": 'AppRequests | summarize failed = countif(Success == false), total = count() '
                             'by service = AppRoleName | extend rate = round(100.0 * failed / total, 2)',
    "events_dead_lettered": 'AppMetrics | where Name == "sh.events.dead_lettered" | summarize value = sum(Sum)',
}


def workspace_id() -> str:
    return os.environ.get("LOG_ANALYTICS_WORKSPACE_ID", "")


async def _token() -> str:
    from azure.identity.aio import DefaultAzureCredential

    async with DefaultAzureCredential() as cred:
        return (await cred.get_token(LA_SCOPE)).token


async def run_named_query(query_id: str, timespan: str, transport: httpx.AsyncBaseTransport | None = None,
                          token: str | None = None) -> dict[str, Any]:
    """Caller must have validated ``query_id`` (in QUERIES) and ``timespan``."""
    ws = workspace_id()
    if not ws:
        return {"error": "metrics unavailable", "query_id": query_id}
    try:
        bearer = token or await _token()
        async with httpx.AsyncClient(timeout=15, transport=transport) as c:
            r = await c.post(LA_URL.format(workspace=ws), json={"query": QUERIES[query_id], "timespan": timespan},
                             headers={"Authorization": f"Bearer {bearer}"})
            r.raise_for_status()
            body = r.json()
        table = (body.get("tables") or [{}])[0]
        cols = [c["name"] for c in table.get("columns", [])]
        rows = [dict(zip(cols, row, strict=False)) for row in table.get("rows", [])]
        return {"query_id": query_id, "timespan": timespan, "rows": rows, "source": f"kql:{query_id}"}
    except Exception as e:  # graceful: ops brief marks the figure unavailable
        log.warning("metrics.query_failed", extra={"kind": type(e).__name__, "operation": query_id})
        return {"error": "metrics unavailable", "query_id": query_id}
