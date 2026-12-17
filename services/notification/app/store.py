"""Idempotent creation of notification rows (unique ``idempotency_key``; ON CONFLICT DO NOTHING)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Notification, Template
from app.domain import TEMPLATES
from sh_common.db import utcnow


async def enqueue(s: AsyncSession, *, key: str, recipient_type: str, recipient_id: str, template_code: str,
                  payload: dict, channel: str | None = None, due_at: datetime | None = None,
                  source_ref: str | None = None, created_by: str | None = None) -> tuple[Notification, bool]:
    """Insert a scheduled notification unless the key exists. Returns (row, created)."""
    if channel is None:
        tpl = await s.get(Template, template_code)
        channel = tpl.channel if tpl else TEMPLATES.get(template_code, ("in_app", ""))[0]
    now = utcnow()
    stmt = insert(Notification).values(
        id=uuid.uuid4(), idempotency_key=key, recipient_type=recipient_type, recipient_id=str(recipient_id),
        channel=channel, template_code=template_code, payload=payload, source_ref=source_ref,
        due_at=due_at or now, status="scheduled", attempts=0, created_by=created_by, created_at=now,
        updated_at=now,
    ).on_conflict_do_nothing(index_elements=["idempotency_key"]).returning(Notification.id)
    new_id = (await s.execute(stmt)).scalar_one_or_none()
    row = (await s.execute(select(Notification).where(Notification.idempotency_key == key)
                           .execution_options(populate_existing=True))).scalar_one()
    return row, new_id is not None


async def cancel_pending(s: AsyncSession, source_ref: str, key_prefix: str) -> int:
    """Cancel still-scheduled rows for a source (e.g. an appointment's reminders)."""
    res = await s.execute(update(Notification).where(
        Notification.source_ref == source_ref, Notification.status == "scheduled",
        Notification.idempotency_key.startswith(key_prefix, autoescape=True),
    ).values(status="cancelled", updated_at=utcnow()))
    return res.rowcount or 0


async def seed_templates(ctx) -> None:
    async with ctx.db.sessionmaker() as s:
        now = utcnow()
        await s.execute(insert(Template).values([
            {"code": c, "channel": ch, "body": body, "created_at": now, "updated_at": now}
            for c, (ch, body) in TEMPLATES.items()]).on_conflict_do_nothing(index_elements=["code"]))
        await s.commit()
