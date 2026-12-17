"""Event dispatch to agents (ADR-013, docs/05 §3.4). Subscription ``agent-layer``.

Handlers run inside the consumer's DB transaction (which also records processed_events). Agent runs are
resilient: any failure is logged and persisted as ``failed_work`` (kind ``agent_event``) in that same
transaction, so the event is never lost silently and is not redelivered forever.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.service import run_graph
from sh_common.models import FailedWork

log = logging.getLogger(__name__)

# event_type -> (agent, intent)
AGENT_EVENTS: dict[str, tuple[str, str]] = {
    "CriticalLabValueDetected": ("lab_results", "critical_alert"),
    "LabResultReady": ("lab_results", "draft_explanation"),
    "PrescriptionIssued": ("pharmacy_safety", "safety_check"),
    "EncounterClosed": ("clinical_docs", "encounter_summary"),
}
OPS_EVENTS = ("StockBelowReorderLevel", "PatientAdmitted", "PatientDischarged", "PatientTransferred",
              "AppointmentBooked", "AppointmentRescheduled", "AppointmentCancelled", "PatientCheckedIn",
              "AppointmentNoShow")

_runtime: dict[str, Any] = {}


def bind_runtime(rt) -> None:
    _runtime["rt"] = rt


def _rt():
    return _runtime["rt"]


def _context(etype: str, d: dict) -> dict:
    keys = ("order_id", "encounter_id", "prescription_id", "alert_id", "patient_id", "result_ref",
            "test_code", "test_codes", "flag", "ordering_doctor_id", "doctor_id", "department_code")
    return {k: d[k] for k in keys if k in d}


async def dispatch_agent(s: AsyncSession, env: dict) -> None:
    rt = _rt()
    etype, d = env["event_type"], env["data"]
    if etype == "LabResultReady" and not d.get("abnormal"):
        return
    agent, intent = AGENT_EVENTS[etype]
    thread_id = f"evt:{env['event_id']}"
    ctx = _context(etype, d)
    if etype == "CriticalLabValueDetected":
        ctx["idempotency_key"] = f"critical:{env['event_id']}"
    state = {"thread_id": thread_id, "trigger": "event",
             "caller": {"sub": "system:orchestrator", "role": "system", "patient_id": None},
             "message": "", "context": ctx, "event": env, "agent": agent, "intent": intent,
             "patient_id": d.get("patient_id"), "attempts": 0}
    try:
        auth = await rt.system_auth()
        values, _ = await run_graph(rt, thread_id, state, auth, agent=agent, intent=intent)
        if values.get("status") == "error":
            s.add(FailedWork(kind="agent_event", ref=env["event_id"], error_code=values.get("error_code")
                             or "AGENT_FAILED", detail={"event_type": etype, "agent": agent}))
    except Exception as e:  # noqa: BLE001 — never lose the event silently
        code = getattr(e, "code", "INTERNAL_ERROR")
        log.exception("event.agent_dispatch_failed", extra={"event_type": etype, "agent": agent,
                                                            "error_code": code})
        s.add(FailedWork(kind="agent_event", ref=env["event_id"], error_code=str(code)[:40],
                         detail={"event_type": etype, "agent": agent}))


async def update_surge(s: AsyncSession, env: dict) -> None:
    """Ops events only feed the in-memory surge heuristic (operations agent reads it in the brief)."""
    rt = _rt()
    etype, d = env["event_type"], env["data"]
    rt.surge.bump(etype)
    if etype == "PatientAdmitted":
        rt.surge.inpatients += 1
    elif etype == "PatientDischarged":
        rt.surge.inpatients = max(0, rt.surge.inpatients - 1)
    elif etype == "PatientCheckedIn" and d.get("type") == "walk_in":
        rt.surge.bump("walk_in")
    snap = rt.surge.snapshot(rt.settings.bed_capacity)
    if snap["surge"]:
        log.warning("ops.surge_warning", extra={"occupancy": snap["occupancy_estimate"]})


HANDLERS = {**{e: dispatch_agent for e in AGENT_EVENTS}, **{e: update_surge for e in OPS_EVENTS}}
