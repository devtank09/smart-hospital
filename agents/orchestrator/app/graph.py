"""Orchestrator LangGraph (docs/05 §3.3).

START → input_guard ─red_flag→ escalate → audit
                    ─blocked→ audit
                    ─ok→ route → agent_call (retry ≤2 on transient) → output_guard
output_guard ─blocked→ audit │ ─needs_confirmation→ reply_user │ ─needs_approval→ approval_request → approval
             ─ok→ execute
approval (interrupt) ─approved→ execute │ ─rejected/expired→ audit
execute → [chain_next → agent_call | audit] → audit → reply_user → END

The approval step uses langgraph ``interrupt()``; the decision API resumes it with ``Command(resume=...)``
on the same ``thread_id``. The approver's token is supplied in the resume config (never in state).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sh_agents.models import DISCLAIMER, AgentRequest, AgentResponse
from sqlalchemy import select

from app import routing
from app.db_models import ApprovalTask
from app.integrations import is_transient
from app.runtime import Auth, Runtime
from sh_common.context import correlation_id_var
from sh_common.privacy import patient_ref
from sh_common.telemetry import M, tracer

log = logging.getLogger(__name__)

REQUIRED_ROLE = {"approve_summary": "doctor", "release_lab_explanation": "doctor",
                 "submit_claim": "billing_officer", "pharmacy_decision": "pharmacist"}
EMERGENCY_GUIDANCE = ("Your message describes symptoms that may need urgent care. If this is an emergency, "
                      "call the emergency number or go to the nearest emergency department now. "
                      "A nurse has been alerted and will contact you.")
FRIENDLY_ERROR = ("The assistant is unavailable right now. Please try again or contact the hospital staff.")
MAX_RETRIES = 2


class OrchState(TypedDict, total=False):
    thread_id: str
    conversation_id: str
    trigger: str  # chat | event | action
    caller: dict  # {sub, role, patient_id} — no token
    message: str
    context: dict
    history: list
    agent_state: dict
    event: dict | None
    agent: str | None
    intent: str
    confidence: float
    route_reason: str
    attempts: int
    retry: bool
    use_system_token: bool
    response: dict | None
    status: str
    reply: str
    citations: list
    data: dict
    error_code: str | None
    approval_id: str | None
    approval_ids: list
    decision: dict | None
    execution: dict | None
    chain: list
    patient_id: str | None
    audited: bool
    hop: str


def _rt(config) -> tuple[Runtime, Auth]:
    c = config["configurable"]
    return c["rt"], c["auth"]


def _agent_request(state: OrchState, agent: str) -> AgentRequest:
    caller = state.get("caller") or {}
    ctx = dict(state.get("context") or {})
    pid = caller.get("patient_id") if caller.get("role") == "patient" else ctx.get("patient_id")
    return AgentRequest(agent=agent, intent=state.get("intent") or "", message=state.get("message") or "",
                        conversation_id=state.get("conversation_id") or "", thread_id=state["thread_id"],
                        user_role=caller.get("role", ""), user_id=caller.get("sub", ""),
                        patient_id=pid or state.get("patient_id"), context=ctx,
                        history=list(state.get("history") or []), state=dict(state.get("agent_state") or {}),
                        event=state.get("event"), correlation_id=correlation_id_var.get())


async def _notify_token(rt: Runtime, auth: Auth) -> str:
    """Notifications are sent as the orchestrator (system); fall back to the caller token locally."""
    try:
        return (await rt.system_auth()).token
    except Exception:  # noqa: BLE001
        return auth.token


def _guard_span(rule: str, result: str) -> None:
    with tracer.start_as_current_span("guardrail.check") as span:
        span.set_attribute("rule", rule)
        span.set_attribute("result", result)


# ------------------------------------------------------------------ nodes
async def input_guard(state: OrchState, config) -> dict:
    rt, _ = _rt(config)
    caller = state.get("caller") or {}
    role = caller.get("role", "")
    if state.get("trigger") != "chat":
        return {"status": "ok"}
    if role not in routing.CHAT_ROLES:
        M.agent_guardrail_blocks.add(1, {"agent": "orchestrator", "rule": "role"})
        _guard_span("role", "blocked")
        return {"status": "blocked", "error_code": "AUTH_FORBIDDEN",
                "reply": "This assistant is not available for your role."}
    if routing.patient_scope_violation(role, caller.get("patient_id"), state.get("context")):
        M.agent_guardrail_blocks.add(1, {"agent": "orchestrator", "rule": "patient_scope"})
        _guard_span("patient_scope", "blocked")
        return {"status": "blocked", "error_code": "GUARDRAIL_BLOCKED",
                "reply": "I can only help with your own records."}
    req = _agent_request(state, "orchestrator")
    res = rt.input_checks("orchestrator", req, red_flags=role in routing.RED_FLAG_ROLES)
    if res is None:  # the guardrail library emits its own guardrail.check spans + block metrics
        return {"status": "ok"}
    status = res.status if res.status in ("escalated", "blocked") else "blocked"
    return {"status": status, "reply": res.reply, "data": dict(res.data or {}),
            "error_code": res.error_code or ("GUARDRAIL_BLOCKED" if status == "blocked" else None)}


def after_input_guard(state: OrchState) -> str:
    s = state.get("status")
    return {"escalated": "escalate", "blocked": "audit"}.get(s or "ok", "route")


async def escalate(state: OrchState, config) -> dict:
    """Red flag → nurse station (in_app, Sev-high) before and regardless of the model."""
    rt, auth = _rt(config)
    n = int((state.get("data") or {}).get("escalation_seq", 1))
    key = f"esc:{state['thread_id']}:{n}"
    notified = False
    try:
        token = await _notify_token(rt, auth)
        await rt.notifier.notify(recipient_type="staff", recipient_id="role:nurse",
                                 template_code="red_flag_escalation",
                                 payload={"thread_id": state["thread_id"], "severity": "high",
                                          "conversation_id": state.get("conversation_id") or ""},
                                 idempotency_key=key, token=token)
        notified = True
    except Exception as e:  # noqa: BLE001 — still show guidance; persist failure for re-drive
        code = getattr(e, "code", "DEP_UNAVAILABLE")
        log.error("escalation.notify_failed", extra={"error_code": code, "thread_id": state["thread_id"]})
        await rt.record_failed_work("notification", key, code, {"template_code": "red_flag_escalation"})
    log.warning("agent.escalated", extra={"agent": "orchestrator", "thread_id": state["thread_id"],
                                          "notified": notified})
    data = dict(state.get("data") or {})
    data.update({"escalated_to": "role:nurse", "notified": notified})
    reply = state.get("reply") or EMERGENCY_GUIDANCE
    return {"status": "escalated", "reply": reply, "data": data, "agent": state.get("agent") or "orchestrator"}


async def route(state: OrchState, config) -> dict:
    rt, _ = _rt(config)
    if state.get("agent"):  # preset by event dispatch / actions
        return {"route_reason": "preset", "confidence": 1.0}
    caller = state.get("caller") or {}
    r = await routing.route(caller.get("role", ""), state.get("message") or "", state.get("context"),
                            None, rt.router_llm)
    if r.reason == "forbidden":
        return {"status": "blocked", "error_code": "AUTH_FORBIDDEN", "route_reason": r.reason,
                "reply": "That assistant is not available for your role."}
    if r.agent is None:
        return {"status": "ok", "reply": r.clarify or "", "route_reason": "clarify", "confidence": r.confidence,
                "data": {"clarify": True}}
    return {"agent": r.agent, "intent": state.get("intent") or r.intent, "confidence": r.confidence,
            "route_reason": r.reason}


def after_route(state: OrchState) -> str:
    if state.get("status") == "blocked" or state.get("route_reason") == "clarify":
        return "audit"
    return "agent_call"


async def agent_call(state: OrchState, config) -> dict:
    rt, auth = _rt(config)
    agent = state["agent"]
    attempts = int(state.get("attempts") or 0)
    if attempts:
        await asyncio.sleep(rt.settings.agent_retry_backoff_seconds * attempts)
    req = _agent_request(state, agent)
    try:
        token = (await rt.system_auth()).token if state.get("use_system_token") else auth.token
        resp: AgentResponse = await asyncio.wait_for(rt.gateway.send(agent, req, token),
                                                     rt.settings.agent_timeout_seconds)
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", None) or ("DEP_TIMEOUT" if isinstance(e, asyncio.TimeoutError)
                                            else "DEP_UNAVAILABLE")
        if is_transient(e) and attempts < MAX_RETRIES:
            log.warning("agent.retry", extra={"agent": agent, "attempt": attempts + 1, "error_code": code})
            return {"attempts": attempts + 1, "retry": True}
        log.error("agent.call_failed", extra={"agent": agent, "error_code": code})
        M.agent_runs.add(1, {"agent": agent, "status": "failed"})
        return {"retry": False, "status": "error", "error_code": code, "reply": FRIENDLY_ERROR, "response": None}
    return {"retry": False, "response": resp.model_dump(mode="json"), "attempts": 0}


def after_agent_call(state: OrchState) -> str:
    if state.get("retry"):
        return "agent_call"
    if state.get("status") == "error" and not state.get("response"):
        return "audit"
    return "output_guard"


async def output_guard(state: OrchState, config) -> dict:
    rt, _ = _rt(config)
    caller = state.get("caller") or {}
    resp = AgentResponse.model_validate(state["response"])
    req = _agent_request(state, resp.agent or state["agent"])
    resp = rt.output_checks(resp.agent or state["agent"], req, resp,
                            patient_facing=caller.get("role") in routing.PATIENT_FACING_ROLES)
    _guard_span("output", resp.status if resp.status == "blocked" else "pass")
    status = resp.status
    if status == "error":
        return {"status": "error", "reply": resp.reply or FRIENDLY_ERROR, "error_code": resp.error_code,
                "response": resp.model_dump(mode="json")}
    if resp.approval is not None and status not in ("blocked", "escalated"):
        status = "needs_approval"
    return {"status": status, "reply": resp.reply, "data": dict(resp.data or {}),
            "citations": [c.model_dump() for c in resp.citations], "agent_state": dict(resp.state or {}),
            "error_code": resp.error_code, "response": resp.model_dump(mode="json"),
            "patient_id": (resp.approval.patient_id if resp.approval else None) or state.get("patient_id")}


def after_output_guard(state: OrchState) -> str:
    return {"blocked": "audit", "error": "audit", "needs_confirmation": "reply_user", "escalated": "escalate",
            "needs_approval": "approval_request", "pending_approval": "approval_request"}.get(
        state.get("status") or "ok", "execute")


async def approval_request(state: OrchState, config) -> dict:
    """Create the approval task (idempotent per thread/action/resource) before pausing."""
    rt, _ = _rt(config)
    resp = AgentResponse.model_validate(state["response"])
    ap = resp.approval
    if ap is None:  # agent said pending_approval without a request — treat as a plain reply
        return {"status": "ok"}
    required_role = REQUIRED_ROLE.get(ap.action_type, ap.required_role)
    agent = resp.agent or state["agent"]
    async with rt.sessionmaker() as s:
        task = (await s.execute(select(ApprovalTask).where(
            ApprovalTask.thread_id == state["thread_id"], ApprovalTask.action_type == ap.action_type,
            ApprovalTask.resource_ref == ap.resource_ref))).scalar_one_or_none()
        if task is None:
            now = datetime.now(UTC)
            task = ApprovalTask(thread_id=state["thread_id"], agent=agent, action_type=ap.action_type,
                                required_role=required_role, patient_ref=patient_ref(ap.patient_id),
                                patient_id=ap.patient_id, resource_ref=ap.resource_ref,
                                draft={**ap.draft, "citations": [c.model_dump() for c in resp.citations],
                                       "disclaimer": DISCLAIMER},
                                status="pending", created_at=now,
                                expires_at=now + timedelta(minutes=rt.settings.approval_timeout_min))
            s.add(task)
            await s.flush()
            caller = state.get("caller") or {}
            await rt.write_audit(actor_id=caller.get("sub", "system"), actor_role=caller.get("role", "system"),
                                 action="create", resource_type="approval_task", resource_id=str(task.id),
                                 patient_id=ap.patient_id, outcome="success", agent=agent, session=s)
            await s.commit()
            log.info("approval.requested", extra={"approval_id": str(task.id), "agent": agent,
                                                  "action_type": ap.action_type, "required_role": required_role,
                                                  "patient_ref": task.patient_ref})
        approval_id = str(task.id)
    ids = list(state.get("approval_ids") or [])
    if approval_id not in ids:
        ids.append(approval_id)
    return {"status": "pending_approval", "approval_id": approval_id, "approval_ids": ids, "decision": None,
            "reply": (resp.reply + "\n\n" if resp.reply else "")
            + f"This has been sent to a {required_role.replace('_', ' ')} for approval."}


def after_approval_request(state: OrchState) -> str:
    return "approval" if state.get("status") == "pending_approval" else "execute"


async def approval(state: OrchState, config) -> dict:
    """Pause (langgraph interrupt). Resumed by the decision API or the expiry sweep."""
    decision = interrupt({"approval_id": state.get("approval_id")})
    return {"decision": decision if isinstance(decision, dict) else {"decision": str(decision)}}


def after_approval(state: OrchState) -> str:
    return "execute" if (state.get("decision") or {}).get("decision") == "approved" else "audit"


async def execute(state: OrchState, config) -> dict:
    """Carry out the approved action through the owning service with the APPROVER's token."""
    rt, auth = _rt(config)
    decision = state.get("decision") or {}
    if decision.get("decision") != "approved":
        return {"status": state.get("status") if state.get("status") != "needs_approval" else "ok"}
    resp = AgentResponse.model_validate(state["response"])
    ap = resp.approval
    assert ap is not None
    agent = resp.agent or state["agent"]
    try:
        out = await rt.executor.execute(ap.action_type, ap.resource_ref,
                                        edited_content=decision.get("edited_content"),
                                        reason=decision.get("reason"), token=auth.token)
        outcome, status = "success", "ok"
        execution = {"status": "done", **(out or {})}
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", "DEP_UNAVAILABLE")
        log.error("approval.execute_failed", extra={"approval_id": state.get("approval_id"), "agent": agent,
                                                   "error_code": code})
        await rt.record_failed_work("approval_execute", str(state.get("approval_id")), code,
                                    {"action_type": ap.action_type})
        outcome, status = "failure", "error"
        execution = {"status": "failed", "error_code": code}
    await rt.write_audit(actor_id=auth.sub, actor_role=auth.role, action="execute",
                         resource_type=ap.action_type, resource_id=ap.resource_ref, patient_id=ap.patient_id,
                         outcome=outcome, agent=agent)
    reply = "Approved and applied." if status == "ok" else "Approved, but applying it failed; staff were notified."
    return {"status": status, "execution": execution, "reply": reply,
            "error_code": None if status == "ok" else execution.get("error_code")}


def after_execute(state: OrchState) -> str:
    if state.get("chain") and state.get("status") == "ok":
        return "chain_next"
    return "audit"


async def chain_next(state: OrchState, config) -> dict:
    """Sequential discharge chain (docs/05 §3.5): clinical_docs → billing_insurance → notify patient."""
    rt, auth = _rt(config)
    chain = list(state.get("chain") or [])
    step = chain.pop(0)
    if step == "notify_patient":
        pid = state.get("patient_id")
        enc = (state.get("context") or {}).get("encounter_id", "")
        if pid:
            key = f"discharge:{enc}:patient"
            try:
                token = await _notify_token(rt, auth)
                await rt.notifier.notify(recipient_type="patient", recipient_id=str(pid),
                                         template_code="discharge_summary_ready",
                                         payload={"encounter_id": str(enc)}, idempotency_key=key, token=token)
            except Exception as e:  # noqa: BLE001
                await rt.record_failed_work("notification", key, getattr(e, "code", "DEP_UNAVAILABLE"))
        return {"chain": chain, "reply": "Discharge chain complete; the patient has been notified.",
                "status": "ok", "hop": "audit"}
    return {"chain": chain, "agent": step, "intent": "claim_precheck" if step == "billing_insurance" else step,
            "attempts": 0, "response": None, "decision": None, "use_system_token": True, "status": "ok",
            "hop": "agent_call"}


def after_chain_next(state: OrchState) -> str:
    return "agent_call" if state.get("hop") == "agent_call" else "audit"


async def audit(state: OrchState, config) -> dict:
    rt, auth = _rt(config)
    caller = state.get("caller") or {}
    status = state.get("status") or "ok"
    decision = (state.get("decision") or {}).get("decision")
    if decision in ("rejected", "expired"):
        status = decision
    outcome = {"ok": "success", "needs_confirmation": "success", "pending_approval": "success",
               "error": "failure"}.get(status, status)
    pid = caller.get("patient_id") if caller.get("role") == "patient" else (
        state.get("patient_id") or (state.get("context") or {}).get("patient_id"))
    await rt.write_audit(actor_id=caller.get("sub", auth.sub), actor_role=caller.get("role", auth.role),
                         action="invoke", resource_type="agent_run", resource_id=state["thread_id"],
                         patient_id=pid, outcome=outcome, agent=state.get("agent") or "orchestrator",
                         purpose=state.get("trigger"))
    return {"audited": True}


async def reply_user(state: OrchState, config) -> dict:
    if not state.get("audited"):  # needs_confirmation path skips the audit node (docs/05 §3.3)
        await audit(state, config)
    return {"audited": True}


# ------------------------------------------------------------------ build
def build_graph(checkpointer):
    g = StateGraph(OrchState)
    for name, fn in (("input_guard", input_guard), ("escalate", escalate), ("route", route),
                     ("agent_call", agent_call), ("output_guard", output_guard),
                     ("approval_request", approval_request), ("approval", approval), ("execute", execute),
                     ("chain_next", chain_next), ("audit", audit), ("reply_user", reply_user)):
        g.add_node(name, fn)
    g.add_edge(START, "input_guard")
    g.add_conditional_edges("input_guard", after_input_guard, ["escalate", "audit", "route"])
    g.add_edge("escalate", "audit")
    g.add_conditional_edges("route", after_route, ["agent_call", "audit"])
    g.add_conditional_edges("agent_call", after_agent_call, ["agent_call", "output_guard", "audit"])
    g.add_conditional_edges("output_guard", after_output_guard,
                            ["audit", "reply_user", "escalate", "approval_request", "execute"])
    g.add_conditional_edges("approval_request", after_approval_request, ["approval", "execute"])
    g.add_conditional_edges("approval", after_approval, ["execute", "audit"])
    g.add_conditional_edges("execute", after_execute, ["chain_next", "audit"])
    g.add_conditional_edges("chain_next", after_chain_next, ["agent_call", "audit"])
    g.add_edge("audit", "reply_user")
    g.add_edge("reply_user", END)
    return g.compile(checkpointer=checkpointer)

