"""Pharmacy & Inventory data model (docs/03 §7)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sh_common.db import Base, TimestampMixin, new_id, utcnow


class Drug(TimestampMixin, Base):
    __tablename__ = "drugs"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    generic_name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    drug_class: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    form: Mapped[str] = mapped_column(String(30), nullable=False)
    strength: Mapped[str] = mapped_column(String(30), nullable=False)
    max_daily_dose: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    unit: Mapped[str] = mapped_column(String(10), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reorder_level: Mapped[int] = mapped_column(Integer, nullable=False, default=20)


class Stock(TimestampMixin, Base):
    __tablename__ = "stock"
    drug_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("drugs.id"), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class QueueItem(TimestampMixin, Base):
    __tablename__ = "queue"
    prescription_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    prescriber_id: Mapped[str | None] = mapped_column(String(80))
    items: Mapped[list] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending_check", index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SafetyCheck(TimestampMixin, Base):
    __tablename__ = "safety_checks"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    prescription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("queue.prescription_id"), nullable=False,
                                                       index=True)
    warnings: Mapped[list] = mapped_column(JSONB, nullable=False)
    ai_generated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(80))


class PharmacistDecision(TimestampMixin, Base):
    __tablename__ = "pharmacist_decisions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    prescription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("queue.prescription_id"), nullable=False,
                                                       index=True)
    decision: Mapped[str] = mapped_column(String(10), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    pharmacist_id: Mapped[str] = mapped_column(String(80), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Dispense(TimestampMixin, Base):
    __tablename__ = "dispenses"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    prescription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("queue.prescription_id"), unique=True,
                                                       nullable=False)
    items: Mapped[list] = mapped_column(JSONB, nullable=False)
    dispensed_by: Mapped[str] = mapped_column(String(80), nullable=False)
    dispensed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
