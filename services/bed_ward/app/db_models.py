"""Bed & Ward data model (docs/03 §9)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from sh_common.db import Base, TimestampMixin, new_id


class Ward(TimestampMixin, Base):
    __tablename__ = "wards"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)  # general | icu | private | pediatric
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)


class Bed(TimestampMixin, Base):
    __tablename__ = "beds"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    ward_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("wards.id"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="free", nullable=False, index=True)
    current_admission_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class Admission(TimestampMixin, Base):
    __tablename__ = "admissions"
    __table_args__ = (
        Index("uq_admissions_active_bed", "bed_id", unique=True, postgresql_where=text("status = 'active'")),
        Index("uq_admissions_active_patient", "patient_id", unique=True,
              postgresql_where=text("status = 'active'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    bed_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("beds.id"), nullable=False)
    admitting_doctor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    discharged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason_code: Mapped[str | None] = mapped_column(String(40))
