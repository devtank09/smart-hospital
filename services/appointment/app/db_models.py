"""Appointment data model (docs/03 §4, ADR-019)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Identity, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sh_common.db import Base, TimestampMixin, new_id, utcnow

ACTIVE_STATUSES = ("booked", "checked_in")


class Appointment(TimestampMixin, Base):
    __tablename__ = "appointments"
    __table_args__ = (
        # ADR-019: no double booking. A race surfaces as IntegrityError -> 409 DB_CONFLICT.
        Index("uq_appointments_doctor_slot_active", "doctor_id", "slot_start", unique=True,
              postgresql_where=text("status IN ('booked','checked_in') AND slot_start IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    code_no: Mapped[int] = mapped_column(BigInteger, Identity(start=1001), unique=True, nullable=False)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    doctor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    department_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    department_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    slot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    slot_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    type: Mapped[str] = mapped_column(String(10), default="scheduled", nullable=False)  # scheduled | walk_in
    status: Mapped[str] = mapped_column(String(12), default="booked", nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(10), nullable=False)  # agent | portal | reception
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consultation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    @property
    def code(self) -> str:
        return f"A-{self.code_no}"


class WaitingList(TimestampMixin, Base):
    __tablename__ = "waiting_list"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    department_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    doctor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    preferred_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="waiting", nullable=False, index=True)
    offered_slot_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    offered_doctor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    offer_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class IdempotencyKey(Base):
    """Idempotency-Key -> original response, kept 24 h (docs/08 §3)."""

    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False,
                                                 index=True)
