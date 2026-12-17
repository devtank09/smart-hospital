"""Orchestrator tables (docs/05 §3.2). LangGraph checkpoint tables are managed by AsyncPostgresSaver.setup()."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import sh_common.models  # noqa: F401  (shared tables: outbox, processed_events, audit_log, failed_work)
from sh_common.db import Base, new_id, utcnow

ACTION_TYPES = ("release_lab_explanation", "approve_summary", "submit_claim", "pharmacy_decision")
APPROVAL_STATUSES = ("pending", "approved", "rejected", "expired")


class ApprovalTask(Base):
    __tablename__ = "approval_tasks"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    agent: Mapped[str] = mapped_column(String(40), nullable=False)
    action_type: Mapped[str] = mapped_column(String(40), nullable=False)
    required_role: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    patient_ref: Mapped[str | None] = mapped_column(String(20))
    resource_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    draft: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(80))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    # Not in the spec table but needed to notify the right patient later (never put in telemetry).
    patient_id: Mapped[str | None] = mapped_column(String(80))

    __table_args__ = (Index("ix_approval_tasks_thread_action_resource", "thread_id", "action_type",
                            "resource_ref", unique=True),)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    agent: Mapped[str | None] = mapped_column(String(40))
    thread_id: Mapped[str | None] = mapped_column(String(120))
    agent_state: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    last_activity: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ConversationMessage(Base):
    """Message text (restricted). 30-day retention purge (app.background.retention_loop)."""

    __tablename__ = "conversation_messages"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey(
        "conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    sender: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant
    agent: Mapped[str | None] = mapped_column(String(40))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False,
                                                 index=True)


class Preference(Base):
    """Long-term memory: only non-clinical preferences, only with consent (docs/05 §8)."""

    __tablename__ = "preferences"
    patient_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    language: Mapped[str | None] = mapped_column(String(16))
    reminder_channel: Mapped[str | None] = mapped_column(String(10))
    consent_ai_memory: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow,
                                                 nullable=False)
