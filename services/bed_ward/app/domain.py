"""Pure business rules for Bed & Ward (BED-1)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

# (code, name, type, capacity) — 300 beds in total (docs/09 §seed data).
SEED_WARDS: list[tuple[str, str, str, int]] = [
    ("GEN-A", "General Ward A", "general", 80),
    ("GEN-B", "General Ward B", "general", 80),
    ("ICU", "Intensive Care Unit", "icu", 30),
    ("PVT", "Private Rooms", "private", 40),
    ("PED", "Pediatric Ward", "pediatric", 40),
    ("EMR-OBS", "Emergency Observation", "general", 30),
]

BED_STATUSES = ("free", "occupied", "cleaning", "maintenance")
MANUAL_STATUSES = ("free", "cleaning", "maintenance")  # 'occupied' is only set by an admission
CANCEL_WINDOW = timedelta(hours=2)


def bed_days(admitted_at: datetime, discharged_at: datetime) -> int:
    """Billable bed days: started days, minimum 1."""
    seconds = max(0.0, (discharged_at - admitted_at).total_seconds())
    return max(1, math.ceil(seconds / 86400))


def can_cancel(admitted_at: datetime, now: datetime) -> bool:
    return now - admitted_at <= CANCEL_WINDOW


def ratio(occupied: int, capacity: int) -> float:
    return round(occupied / capacity, 4) if capacity else 0.0
