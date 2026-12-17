"""Notification REST API v1 (docs/03 §10, NOT-1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Notification, Template
from app.domain import check_payload
from app.store import enqueue
from sh_common.app import CtxDep, SessionDep
from sh_common.audit import audit
from sh_common.auth import ALL_ROLES, STAFF_ROLES, Caller, require_role
from sh_common.errors import Forbidden, NotFound, ValidationFailed

router = APIRouter(prefix="/v1", tags=["notification"])
mock_router = APIRouter(prefix="/mock", tags=["mock"])
READERS = require_role(*(r for r in ALL_ROLES if r != "sre"))


class NotificationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str | None = Field(default=None, min_length=3, max_length=160)
    recipient_type: Literal["patient", "staff"]
    recipient_id: str = Field(min_length=1, max_length=80)
    channel: Literal["sms", "email", "in_app"] | None = None
    template_code: str = Field(min_length=2, max_length=40)
    payload: dict = Field(default_factory=dict)
    due_at: datetime | None = None
    source_ref: str | None = Field(default=None, max_length=80)


def out(n: Notification) -> dict:
    return {"id": str(n.id), "idempotency_key": n.idempotency_key, "recipient_type": n.recipient_type,
            "recipient_id": n.recipient_id, "channel": n.channel, "template_code": n.template_code,
            "payload": n.payload, "due_at": n.due_at.isoformat(), "status": n.status, "attempts": n.attempts,
            "last_error_code": n.last_error_code, "sent_at": n.sent_at.isoformat() if n.sent_at else None,
            "created_at": n.created_at.isoformat() if n.created_at else None}


def _owns(caller: Caller, recipient_type: str, recipient_id: str) -> bool:
    if caller.role in ("admin", "system"):
        return True
    if caller.role == "patient":
        return recipient_type == "patient" and recipient_id == str(caller.patient_id)
    return recipient_id in {caller.sub, str(caller.staff_id), f"role:{caller.role}"}


@router.post("/notifications", status_code=201)
async def create_notification(body: NotificationIn, caller: Caller = Depends(require_role("system", *STAFF_ROLES)),
                              idempotency_key: str | None = Header(default=None, alias="idempotency-key"),
                              s: AsyncSession = Depends(SessionDep)):
    key = body.idempotency_key or idempotency_key
    if not key:
        raise ValidationFailed("idempotency_key is required",
                               details=[{"field": "idempotency_key", "issue": "required"}])
    problems = check_payload(body.payload)
    if problems:
        raise ValidationFailed("payload may only contain identifiers and times",
                               details=[{"field": "payload", "issue": p} for p in problems])
    if await s.get(Template, body.template_code) is None:
        raise ValidationFailed("Unknown template_code", details=[{"field": "template_code", "issue": "unknown"}])
    row, created = await enqueue(s, key=key, recipient_type=body.recipient_type, recipient_id=body.recipient_id,
                                 template_code=body.template_code, payload=body.payload, channel=body.channel,
                                 due_at=body.due_at, source_ref=body.source_ref, created_by=caller.sub)
    await s.commit()
    return JSONResponse(out(row), status_code=201 if created else 200)


@router.get("/notifications/{notification_id}")
async def get_notification(notification_id: uuid.UUID, caller: Caller = Depends(READERS),
                           s: AsyncSession = Depends(SessionDep)):
    n = await s.get(Notification, notification_id)
    if n is None:
        raise NotFound("Notification not found")
    if not (_owns(caller, n.recipient_type, n.recipient_id) or (n.created_by and n.created_by == caller.sub)):
        raise Forbidden("Not the sender or recipient of this notification")
    return out(n)


@router.get("/notifications")
async def list_notifications(recipient_id: str | None = None, status: str | None = None,
                             channel: str | None = None, limit: int = Query(50, ge=1, le=200),
                             caller: Caller = Depends(READERS), s: AsyncSession = Depends(SessionDep)):
    if recipient_id is None:
        recipient_id = str(caller.patient_id) if caller.role == "patient" else (caller.staff_id or caller.sub)
    rtype = "patient" if caller.role == "patient" else None
    if caller.role == "patient" and not _owns(caller, "patient", recipient_id):
        raise Forbidden("Patients may only read their own notifications")
    if caller.role != "patient" and not _owns(caller, "staff", recipient_id):
        raise Forbidden("Staff may only read their own (or their role's) inbox")
    q = select(Notification).where(Notification.recipient_id == recipient_id)
    if rtype:
        q = q.where(Notification.recipient_type == rtype)
    if status:
        q = q.where(Notification.status == status)
    if channel:
        q = q.where(Notification.channel == channel)
    rows = (await s.execute(q.order_by(Notification.due_at.desc()).limit(limit))).scalars().all()
    if any(n.recipient_type == "patient" for n in rows):
        await audit(s, caller, "read", "notification", recipient_id, patient_id=recipient_id, commit=True)
    return {"items": [out(n) for n in rows]}


@mock_router.get("/outbox")
async def mock_outbox(caller: Caller = Depends(require_role("admin", "sre", "system", *STAFF_ROLES)),
                      ctx=Depends(CtxDep)):
    if ctx.settings.environment not in ("local", "test"):
        raise NotFound("Not available in this environment")
    provider = ctx.extra.get("provider")
    return {"items": list(getattr(provider, "outbox", []))}
