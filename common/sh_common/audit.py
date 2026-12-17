"""Append-only audit of restricted-data access (docs/06 §4, ADR-016)."""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from sh_common.auth import Caller
from sh_common.context import correlation_id_var
from sh_common.models import AuditLog
from sh_common.privacy import patient_ref

log = logging.getLogger("sh.audit")


async def audit(session: AsyncSession, caller: Caller, action: str, resource_type: str, resource_id,
                patient_id=None, outcome: str = "success", purpose: str | None = None,
                source_ip: str | None = None, commit: bool = False) -> None:
    """Write an audit row (in the caller's transaction unless commit=True) and an audit=true log line."""
    pref = patient_ref(patient_id)
    row = AuditLog(actor_id=caller.actor_id, actor_role=caller.role, action=action,
                   resource_type=resource_type, resource_id=str(resource_id), patient_ref=pref,
                   purpose=purpose or caller.purpose, outcome=outcome, source_ip=source_ip,
                   correlation_id=correlation_id_var.get(),
                   ai_agent=caller.agent if caller.role == "system" else None)
    session.add(row)
    if commit:
        await session.commit()
    log.info("audit.record", extra={"audit": True, "action": action, "resource_type": resource_type,
                                    "resource_id": str(resource_id), "patient_ref": pref,
                                    "actor_role": caller.role, "outcome": outcome,
                                    "purpose": purpose or caller.purpose})
