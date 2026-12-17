"""Orchestrator API (docs/05 §3.1). Mounted by APIM under /api/agents."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import service
from app.db_models import ApprovalTask, Preference
from app.runtime import Runtime
from sh_common.app import SessionDep
from sh_common.auth import Caller, public, require_role
from sh_common.errors import ValidationFailed

router = APIRouter(prefix="/v1", tags=["orchestrator"])
card_router = APIRouter(tags=["a2a"])

CHAT = require_role("patient", "receptionist", "nurse", "doctor", "pharmacist", "billing_officer", "admin")
APPROVERS = require_role("doctor", "pharmacist", "billing_officer", "nurse")


def get_rt(request: Request) -> Runtime:
    return request.app.state.ctx.extra["runtime"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatContext(BaseModel):
    model_config = ConfigDict(extra="allow")
    patient_id: str | None = None
    encounter_id: str | None = None
    invoice_id: str | None = None


class ChatIn(_In):
    conversation_id: str | None = None
    message: str = Field(min_length=1, max_length=4000)
    context: ChatContext = Field(default_factory=ChatContext)


class DischargeIn(_In):
    encounter_id: str = Field(min_length=1, max_length=80)
    invoice_id: str | None = Field(default=None, max_length=80)  # needed by the billing pre-check step


class DecisionIn(_In):
    decision: Literal["approve", "reject"]
    edited_content: Any = None
    reason: str | None = Field(default=None, max_length=2000)


class PreferenceIn(_In):
    language: str | None = Field(default=None, max_length=16)
    reminder_channel: Literal["sms", "email", "in_app"] | None = None
    consent_ai_memory: bool = False


def _ctx(body: ChatIn) -> dict:
    return {k: v for k, v in body.context.model_dump().items() if v is not None}


@router.post("/chat")
async def chat(body: ChatIn, caller: Caller = Depends(CHAT), s: AsyncSession = Depends(SessionDep),
               rt: Runtime = Depends(get_rt)):
    return await service.run_chat(rt, s, caller, body.message, body.conversation_id, _ctx(body))


@router.post("/chat/stream")
async def chat_stream(body: ChatIn, request: Request, caller: Caller = Depends(CHAT),
                      rt: Runtime = Depends(get_rt)):
    """SSE: ``event: status`` per graph step, then ``event: message`` with the final reply."""
    queue: asyncio.Queue = asyncio.Queue()
    sessionmaker = request.app.state.ctx.db.sessionmaker

    async def on_node(node: str) -> None:
        if not node.startswith("__"):
            await queue.put(("status", {"stage": node}))

    async def work() -> None:
        try:
            async with sessionmaker() as s:
                out = await service.run_chat(rt, s, caller, body.message, body.conversation_id, _ctx(body),
                                             on_node)
            await queue.put(("message", out))
        except Exception as e:  # noqa: BLE001
            await queue.put(("error", {"code": getattr(e, "code", "INTERNAL_ERROR"),
                                       "message": getattr(e, "message", "Unexpected error")}))
        finally:
            await queue.put(None)

    async def gen():
        yield _sse("status", {"stage": "received"})
        task = asyncio.create_task(work())
        try:
            while (item := await queue.get()) is not None:
                yield _sse(*item)
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/actions/discharge-summary")
async def discharge_summary(body: DischargeIn, caller: Caller = Depends(require_role("doctor")),
                            rt: Runtime = Depends(get_rt)):
    return await service.start_discharge_chain(rt, caller, body.encounter_id, body.invoice_id)


@router.post("/actions/ops-brief")
async def ops_brief(caller: Caller = Depends(require_role("admin")), rt: Runtime = Depends(get_rt)):
    return await service.run_ops_brief(rt, caller)


@router.get("/approvals")
async def list_approvals(status: Literal["pending", "approved", "rejected", "expired"] = "pending",
                         caller: Caller = Depends(APPROVERS), s: AsyncSession = Depends(SessionDep)):
    rows = (await s.execute(select(ApprovalTask).where(ApprovalTask.required_role == caller.role,
                                                       ApprovalTask.status == status)
                            .order_by(ApprovalTask.created_at.desc()).limit(200))).scalars().all()
    return {"items": [service.task_out(t) for t in rows]}


@router.get("/approvals/{approval_id}")
async def get_approval(approval_id: str, caller: Caller = Depends(APPROVERS), s: AsyncSession = Depends(SessionDep),
                       rt: Runtime = Depends(get_rt)):
    t = await service.load_task_for(s, caller, approval_id)
    await rt.write_audit(actor_id=caller.sub, actor_role=caller.role, action="read", resource_type="approval_task",
                         resource_id=str(t.id), patient_id=t.patient_id, outcome="success", agent=t.agent,
                         session=s)
    await s.commit()
    return service.task_out(t, detail=True)


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: str, body: DecisionIn, caller: Caller = Depends(APPROVERS),
                 s: AsyncSession = Depends(SessionDep), rt: Runtime = Depends(get_rt)):
    if body.decision == "reject" and not (body.reason or "").strip():
        raise ValidationFailed("A reason is required to reject", details=[{"field": "reason", "issue": "required"}])
    return await service.decide(rt, s, caller, approval_id, body.decision, body.edited_content, body.reason)


@router.get("/preferences/me")
async def get_preferences(caller: Caller = Depends(require_role("patient")), s: AsyncSession = Depends(SessionDep)):
    p = await s.get(Preference, str(caller.patient_id or caller.sub))
    if p is None:
        return {"consent_ai_memory": False, "language": None, "reminder_channel": None}
    return {"consent_ai_memory": p.consent_ai_memory, "language": p.language, "reminder_channel": p.reminder_channel}


@router.put("/preferences/me")
async def put_preferences(body: PreferenceIn, caller: Caller = Depends(require_role("patient")),
                          s: AsyncSession = Depends(SessionDep)):
    """Long-term memory only with consent: without consent nothing but the (false) flag is kept."""
    pid = str(caller.patient_id or caller.sub)
    p = await s.get(Preference, pid) or Preference(patient_id=pid)
    p.consent_ai_memory = body.consent_ai_memory
    p.language = body.language if body.consent_ai_memory else None
    p.reminder_channel = body.reminder_channel if body.consent_ai_memory else None
    s.add(p)
    await s.commit()
    return {"consent_ai_memory": p.consent_ai_memory, "language": p.language, "reminder_channel": p.reminder_channel}


AGENT_CARD = {
    "name": "orchestrator",
    "description": "Smart Hospital orchestrator: routes requests to specialist agents, applies guardrails, "
                   "manages human approvals. Never changes clinical data itself.",
    "url": "/v1/chat",
    "version": "1.0",
    "skills": [{"id": "chat", "name": "Hospital assistant chat"},
               {"id": "discharge_chain", "name": "Discharge summary chain"},
               {"id": "ops_brief", "name": "Operations brief"}],
    "authentication": {"schemes": ["bearer"]},
}


@card_router.get("/.well-known/agent.json", dependencies=[Depends(public())])
async def agent_card():
    return AGENT_CARD
