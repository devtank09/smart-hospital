"""EMR data model (docs/03 §5)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sh_common.db import Base, TimestampMixin, new_id, utcnow


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=new_id)


class Chart(TimestampMixin, Base):
    __tablename__ = "charts"
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    mrn: Mapped[str | None] = mapped_column(String(20))


class Allergy(TimestampMixin, Base):
    __tablename__ = "allergies"
    id: Mapped[uuid.UUID] = _id()
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    substance: Mapped[str] = mapped_column(String(80), nullable=False)
    substance_class: Mapped[str | None] = mapped_column(String(80))
    reaction: Mapped[str | None] = mapped_column(String(120))
    severity: Mapped[str] = mapped_column(String(16), default="moderate", nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(80), nullable=False)


class Encounter(TimestampMixin, Base):
    __tablename__ = "encounters"
    id: Mapped[uuid.UUID] = _id()
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    admission_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    type: Mapped[str] = mapped_column(String(10), nullable=False)  # opd | ipd | walk_in
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)  # open|closed|entered_in_error
    doctor_id: Mapped[str | None] = mapped_column(String(80))
    department_code: Mapped[str | None] = mapped_column(String(10))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Vital(TimestampMixin, Base):
    __tablename__ = "vitals"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    bp_sys: Mapped[int | None] = mapped_column(Integer)
    bp_dia: Mapped[int | None] = mapped_column(Integer)
    pulse: Mapped[int | None] = mapped_column(Integer)
    temp_c: Mapped[float | None] = mapped_column(Float)
    spo2: Mapped[int | None] = mapped_column(Integer)
    resp_rate: Mapped[int | None] = mapped_column(Integer)
    weight_kg: Mapped[float | None] = mapped_column(Float)
    recorded_by: Mapped[str] = mapped_column(String(80), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Note(TimestampMixin, Base):
    __tablename__ = "notes"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    author_id: Mapped[str] = mapped_column(String(80), nullable=False)


class NoteVersion(Base):
    """Append-only: an amendment adds a row; rows are never updated or deleted (EMR-1)."""

    __tablename__ = "note_versions"
    note_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("notes.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    author_id: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    amend_reason: Mapped[str | None] = mapped_column(String(200))


class Diagnosis(TimestampMixin, Base):
    __tablename__ = "diagnoses"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    description: Mapped[str] = mapped_column(String(200), nullable=False)


class LabOrder(TimestampMixin, Base):
    __tablename__ = "lab_orders"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    tests: Mapped[list[str]] = mapped_column(ARRAY(String(20)), nullable=False)
    ordered_by: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ordered", nullable=False)  # ordered | resulted
    result_ref: Mapped[str | None] = mapped_column(String(120))


class Prescription(TimestampMixin, Base):
    __tablename__ = "prescriptions"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    prescriber_id: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="issued", nullable=False)


class PrescriptionItem(TimestampMixin, Base):
    __tablename__ = "prescription_items"
    id: Mapped[uuid.UUID] = _id()
    prescription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prescriptions.id"), nullable=False, index=True)
    drug_id: Mapped[str] = mapped_column(String(80), nullable=False)
    dose: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(20), nullable=False)
    frequency: Mapped[str] = mapped_column(String(40), nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    route: Mapped[str] = mapped_column(String(20), default="oral", nullable=False)


class TriageNote(TimestampMixin, Base):
    __tablename__ = "triage_notes"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    urgency: Mapped[str] = mapped_column(String(12), nullable=False)
    department_code: Mapped[str | None] = mapped_column(String(10))
    reasons: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    red_flags: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)


class Summary(TimestampMixin, Base):
    __tablename__ = "summaries"
    id: Mapped[uuid.UUID] = _id()
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)  # encounter | discharge
    status: Mapped[str] = mapped_column(String(12), default="draft", nullable=False)
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(80))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reject_reason: Mapped[str | None] = mapped_column(String(200))
