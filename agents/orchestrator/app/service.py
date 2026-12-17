"""Use cases on top of the graph: chat turns, actions, approval decisions, expiry sweep, event dispatch."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.types import Command
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import ApprovalTask, Conversation, ConversationMessage, Preference
from app.graph import FRIENDLY_ERROR
from app.runtime import Auth, Runtime
from sh_common.auth import Caller
from sh_common.errors import ApprovalExpired, Conflict, Forbidden, NotFound, ValidationFailed
from sh_common.telemetry import M, tracer

log = logging.getLogger(__name__)
OnNode = Callable[[str], Awaitable[None]] | None


def _config(rt: Runtime, thread_id: str, auth: Auth) -> dict:
    return {"configurable": {"thread_id": thread_id, "rt": rt, "auth": auth}}


async def run_graph(rt: Runtime, thread_id: str, inp: Any, auth: Auth, on_node: OnNode = None,
                    agent: str = "orchestrator", intent: str = "") -> tuple[dict, bool]:
    """Run (or resume) a thread. Returns (state values, interrupted)."""
    config = _config(rt, thread_id, auth)
    with tracer.start_as_current_span("agent.run") as span:
        span.set_attribute("agent", agent)
        span.set_attribute("intent", intent)
        async for chunk in rt.graph.astream(inp, config, stream_mode="updates"):
            if on_node:
                for node in chunk:
                    await on_node(node)
        snap = await rt.graph.aget_state(config)
        values = dict(snap.values or {})
        span.set_attribute("status", values.get("status") or "")
    return values, bool(snap.next)


def _out(values: dict, conversation_id: str | None = None) -> dict:
    status = values.get("status") or "ok"
    if status == "needs_approval":
        status = "pending_approval"
    return {"conversation_id": conversation_id or values.get("conversation_id") or "",
            "thread_id": values.get("thread_id"), "reply": values.get("reply") or "",
            "agent": values.get("agent") or "orchestrator", "status": status,
            "citations": values.get("citations") or [], "ai_generated": True,
            "approval_id": values.get("approval_id"), "error_code": values.get("error_code"),
            "data": values.get("data") or {}}


# ------------------------------------------------------------------ chat
async def run_chat(rt: Runtime, s: AsyncSession, caller: Caller, message: str, conversation_id: str | None,
                   context: dict, on_node: OnNode = None) -> dict:
    conv: Conversation | None = None
    if conversation_id:
        try:
            conv = await s.get(Conversation, uuid.UUID(str(conversation_id)))
        except ValueError:
            conv = None
        if conv is None or conv.user_id != caller.sub:
            raise NotFound("Conversation not found")
    if conv is None:
        conv = Conversation(id=uuid.uuid4(), user_id=caller.sub, role=caller.role, agent_state={})
        s.add(conv)
        await s.flush()
    rows = (await s.execute(select(ConversationMessage).where(ConversationMessage.conversation_id == conv.id)
                            .order_by(ConversationMessage.created_at.desc())
                            .limit(rt.settings.history_turns))).scalars().all()
    history = [{"role": "user" if m.sender == "user" else "assistant", "content": m.content}
               for m in reversed(rows)]
    ctx = dict(context or {})
    if caller.role == "patient" and caller.patient_id:
        pref = await s.get(Preference, str(caller.patient_id))
        if pref and pref.consent_ai_memory:
            ctx["preferences"] = {"language": pref.language, "reminder_channel": pref.reminder_channel}
    thread_id = f"chat:{conv.id}:{uuid.uuid4().hex[:8]}"
    state = {"thread_id": thread_id, "conversation_id": str(conv.id), "trigger": "chat",
             "caller": {"sub": caller.sub, "role": caller.role, "patient_id": caller.patient_id},
             "message": message, "context": ctx, "history": history,
             "agent_state": dict(conv.agent_state or {}), "attempts": 0}
    auth = Auth(token=caller.token, sub=caller.sub, role=caller.role, patient_id=caller.patient_id)
    try:
        values, _ = await run_graph(rt, thread_id, state, auth, on_node, intent="chat")
    except Exception as e:  # noqa: BLE001 — never 500 a chat turn; record the run
        code = getattr(e, "code", "INTERNAL_ERROR")
        log.exception("orchestrator.run_failed", extra={"error_code": code})
        await rt.write_audit(actor_id=caller.sub, actor_role=caller.role, action="invoke",
                             resource_type="agent_run", resource_id=thread_id, patient_id=None,
                             outcome="failure", agent="orchestrator", purpose="chat")
        values = {"thread_id": thread_id, "status": "error", "reply": FRIENDLY_ERROR, "error_code": code}
    out = _out(values, str(conv.id))
    now = datetime.now(UTC)
    s.add(ConversationMessage(conversation_id=conv.id, sender="user", content=message, created_at=now))
    s.add(ConversationMessage(conversation_id=conv.id, sender="assistant", agent=out["agent"],
                              content=out["reply"], created_at=now + timedelta(microseconds=1)))
    conv.agent = out["agent"]
    conv.thread_id = thread_id
    conv.last_activity = now
    if out["status"] == "needs_confirmation":
        conv.agent_state = dict(values.get("agent_state") or {})
    elif out["status"] in ("ok", "pending_approval"):
        conv.agent_state = {}
    await s.commit()
    return out


# ------------------------------------------------------------------ actions
async def start_discharge_chain(rt: Runtime, caller: Caller, encounter_id: str,
                                invoice_id: str | None = None) -> dict:
    thread_id = f"discharge:{encounter_id}:{uuid.uuid4().hex[:8]}"
    state = {"thread_id": thread_id, "trigger": "action",
             "caller": {"sub": caller.sub, "role": caller.role, "patient_id": None},
             "message": "", "agent": "clinical_docs",
             "context": {k: v for k, v in {"encounter_id": encounter_id, "invoice_id": invoice_id,
                                            "kind": "discharge"}.items() if v},
             "intent": "discharge_summary", "chain": ["billing_insurance", "notify_patient"], "attempts": 0}
    values, _ = await run_graph(rt, thread_id, state, Auth(caller.token, caller.sub, caller.role),
                                agent="clinical_docs", intent="discharge_summary")
    return _out(values)


async def run_ops_brief(rt: Runtime, caller: Caller) -> dict:
    thread_id = f"ops-brief:{uuid.uuid4().hex[:12]}"
    state = {"thread_id": thread_id, "trigger": "action",
             "caller": {"sub": caller.sub, "role": caller.role, "patient_id": None}, "message": "",
             "context": {"surge": rt.surge.snapshot(rt.settings.bed_capacity)}, "agent": "operations",
             "intent": "ops_brief", "attempts": 0}
    values, _ = await run_graph(rt, thread_id, state, Auth(caller.token, caller.sub, caller.role),
                                agent="operations", intent="ops_brief")
    return _out(values)


# ------------------------------------------------------------------ approvals
def task_out(t: ApprovalTask, detail: bool = False) -> dict:
    d = {"id": str(t.id), "agent": t.agent, "action_type": t.action_type, "required_role": t.required_role,
         "resource_ref": t.resource_ref, "patient_ref": t.patient_ref, "status": t.status,
         "created_at": t.created_at, "expires_at": t.expires_at}
    if detail:
        d.update({"thread_id": t.thread_id, "draft": t.draft, "decided_by": t.decided_by,
                  "decided_at": t.decided_at, "reason": t.reason})
    return d


async def load_task_for(s: AsyncSession, caller: Caller, approval_id: str, lock: bool = False) -> ApprovalTask:
    try:
        tid = uuid.UUID(str(approval_id))
    except ValueError as e:
        raise NotFound("Approval not found") from e
    q = select(ApprovalTask).where(ApprovalTask.id == tid)
    if lock:
        q = q.with_for_update()
    t = (await s.execute(q)).scalar_one_or_none()
    if t is None:
        raise NotFound("Approval not found")
    if t.required_role != caller.role:
        raise Forbidden("This approval is assigned to another role")
    return t


def _record_decision_metrics(t: ApprovalTask, outcome: str) -> float:
    wait_ms = max(0.0, (datetime.now(UTC) - t.created_at).total_seconds() * 1000)
    M.agent_approvals.add(1, {"agent": t.agent, "outcome": outcome})
    M.agent_approval_wait_ms.record(wait_ms, {"agent": t.agent})
    with tracer.start_as_current_span("approval.wait") as span:
        span.set_attribute("agent", t.agent)
        span.set_attribute("role", t.required_role)
        span.set_attribute("outcome", outcome)
        span.set_attribute("wait_ms", wait_ms)
    return wait_ms


async def decide(rt: Runtime, s: AsyncSession, caller: Caller, approval_id: str, decision: str,
                 edited_content: Any = None, reason: str | None = None) -> dict:
    if decision not in ("approve", "reject"):
        raise ValidationFailed("decision must be approve or reject")
    if decision == "reject" and not (reason or "").strip():
        raise ValidationFailed("A reason is required to reject", details=[{"field": "reason", "issue": "required"}])
    t = await load_task_for(s, caller, approval_id, lock=True)
    overdue = t.status == "pending" and t.expires_at <= datetime.now(UTC)
    if t.status == "expired" or overdue:
        tid = t.id
        await s.rollback()
        if overdue:
            await expire_task(rt, tid)
        raise ApprovalExpired("This approval has expired")
    if t.status != "pending":
        raise Conflict(f"Approval already {t.status}")
    outcome = "approved" if decision == "approve" else "rejected"
    t.status, t.decided_by, t.decided_at = outcome, caller.sub, datetime.now(UTC)
    t.reason = (reason or "").strip() or None
    await rt.write_audit(actor_id=caller.sub, actor_role=caller.role,
                         action="approve" if outcome == "approved" else "reject",
                         resource_type="approval_task", resource_id=str(t.id), patient_id=t.patient_id,
                         outcome="success", agent=t.agent, session=s)
    await s.commit()
    wait_ms = _record_decision_metrics(t, outcome)
    log.info("approval.decided", extra={"approval_id": str(t.id), "agent": t.agent, "outcome": outcome,
                                        "wait_ms": round(wait_ms), "actor_role": caller.role})
    resume = {"decision": outcome, "edited_content": edited_content, "reason": t.reason, "approver": caller.sub}
    auth = Auth(token=caller.token, sub=caller.sub, role=caller.role)
    values, execution = await _resume_or_execute(rt, t, resume, auth)
    return {"approval_id": str(t.id), "status": t.status, "execution": execution,
            "thread_status": values.get("status"), "next_approval_id": _next_approval(values, str(t.id))}


def _next_approval(values: dict, current: str) -> str | None:
    aid = values.get("approval_id")
    return aid if aid and aid != current and values.get("status") == "pending_approval" else None


async def _resume_or_execute(rt: Runtime, t: ApprovalTask, resume: dict, auth: Auth) -> tuple[dict, dict | None]:
    config = _config(rt, t.thread_id, auth)
    snap = await rt.graph.aget_state(config)
    if snap.next:
        values, _ = await run_graph(rt, t.thread_id, Command(resume=resume), auth, agent=t.agent,
                                    intent="approval_resume")
        return values, values.get("execution") if resume["decision"] == "approved" else None
    # Checkpoint lost (e.g. in-memory saver restarted): carry out the effect directly.
    log.warning("approval.thread_missing", extra={"approval_id": str(t.id), "agent": t.agent})
    if resume["decision"] != "approved":
        return {}, None
    try:
        out = await rt.executor.execute(t.action_type, t.resource_ref, edited_content=resume["edited_content"],
                                        reason=resume["reason"], token=auth.token)
        execution = {"status": "done", **(out or {})}
        outcome = "success"
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", "DEP_UNAVAILABLE")
        await rt.record_failed_work("approval_execute", str(t.id), code, {"action_type": t.action_type})
        execution, outcome = {"status": "failed", "error_code": code}, "failure"
    await rt.write_audit(actor_id=auth.sub, actor_role=auth.role, action="execute", resource_type=t.action_type,
                         resource_id=t.resource_ref, patient_id=t.patient_id, outcome=outcome, agent=t.agent)
    return {}, execution


async def expire_task(rt: Runtime, task_id: uuid.UUID) -> bool:
    """Mark one pending task expired + escalation + failed_work + metric (T21). Returns True if expired."""
    async with rt.sessionmaker() as s:
        res = await s.execute(update(ApprovalTask).where(ApprovalTask.id == task_id,
                                                         ApprovalTask.status == "pending")
                              .values(status="expired", decided_at=datetime.now(UTC), decided_by="system")
                              .returning(ApprovalTask.id))
        if res.first() is None:
            await s.rollback()
            return False
        t = await s.get(ApprovalTask, task_id)
        await rt.record_failed_work("approval_expired", str(task_id), "APPROVAL_EXPIRED",
                                    {"agent": t.agent, "action_type": t.action_type,
                                     "required_role": t.required_role}, session=s)
        await rt.write_audit(actor_id="system:orchestrator", actor_role="system", action="expire",
                             resource_type="approval_task", resource_id=str(task_id), patient_id=t.patient_id,
                             outcome="expired", agent=t.agent, session=s)
        await s.commit()
    _record_decision_metrics(t, "expired")
    log.warning("approval.expired", extra={"approval_id": str(task_id), "agent": t.agent,
                                           "error_code": "APPROVAL_EXPIRED", "required_role": t.required_role})
    key = f"approval-expired:{task_id}"
    try:
        sys_auth = await rt.system_auth()
        await rt.notifier.notify(recipient_type="staff", recipient_id=f"role:{t.required_role}",
                                 template_code="approval_expired",
                                 payload={"approval_id": str(task_id), "action_type": t.action_type},
                                 idempotency_key=key, token=sys_auth.token)
    except Exception as e:  # noqa: BLE001
        await rt.record_failed_work("notification", key, getattr(e, "code", "DEP_UNAVAILABLE"))
    try:
        sys_auth = await rt.system_auth()
        config = _config(rt, t.thread_id, sys_auth)
        if (await rt.graph.aget_state(config)).next:
            await run_graph(rt, t.thread_id, Command(resume={"decision": "expired"}), sys_auth, agent=t.agent,
                            intent="approval_expired")
    except Exception:  # noqa: BLE001
        log.exception("approval.expire_resume_failed", extra={"approval_id": str(task_id), "agent": t.agent})
    return True


async def expire_due(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        ids = (await s.execute(select(ApprovalTask.id).where(ApprovalTask.status == "pending",
                                                             ApprovalTask.expires_at <= datetime.now(UTC))
                               .limit(100))).scalars().all()
    n = 0
    for i in ids:
        n += int(await expire_task(rt, i))
    return n


async def purge_old_messages(rt: Runtime) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=rt.settings.retention_days)
    async with rt.sessionmaker() as s:
        res = await s.execute(delete(ConversationMessage).where(ConversationMessage.created_at < cutoff))
        await s.commit()
    return res.rowcount or 0
