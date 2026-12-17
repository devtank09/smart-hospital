"""Pure EMR business rules."""

from __future__ import annotations

NOTE_KINDS = ("complaint", "findings", "diagnosis", "plan")
URGENCIES = ("emergency", "urgent", "standard", "non_urgent")
SUMMARY_KINDS = ("encounter", "discharge")
DEFAULT_DEPARTMENT = "GEN"


def encounter_type_for_checkin(checkin_type: str) -> str:
    """PatientCheckedIn.type scheduled → opd, walk_in → walk_in."""
    return "walk_in" if checkin_type == "walk_in" else "opd"


def consultation_services(department_code: str | None) -> list[str]:
    """Tariff codes billed when an OPD encounter is closed (EncounterClosed.services)."""
    return [f"CONSULT-{(department_code or DEFAULT_DEPARTMENT).upper()}"]


def next_version(current: int) -> int:
    return current + 1
