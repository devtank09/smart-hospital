"""Pure business rules: slot generation from weekly schedules (DOC-1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta


@dataclass(frozen=True)
class ScheduleRule:
    weekday: int
    start_time: time
    end_time: time
    slot_minutes: int


def generate_slot_times(rules: list[ScheduleRule], from_date: date, to_date: date) -> list[tuple[datetime, datetime]]:
    """Return (start, end) pairs in UTC for every slot defined by ``rules`` between the dates (inclusive)."""
    if to_date < from_date:
        raise ValueError("to_date before from_date")
    out: list[tuple[datetime, datetime]] = []
    d = from_date
    while d <= to_date:
        for r in rules:
            if r.weekday != d.weekday():
                continue
            cur = datetime.combine(d, r.start_time, tzinfo=UTC)
            end = datetime.combine(d, r.end_time, tzinfo=UTC)
            step = timedelta(minutes=r.slot_minutes)
            while cur + step <= end:
                out.append((cur, cur + step))
                cur += step
        d += timedelta(days=1)
    return sorted(set(out))
