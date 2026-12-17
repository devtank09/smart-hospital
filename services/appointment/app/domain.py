"""Pure-ish business rules: slot-definition cache (ADR-019), free-slot computation, wait statistics."""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

CACHE_TTL_SECONDS = 60.0
OFFER_TTL = timedelta(minutes=30)


class SlotSource(Protocol):
    async def get(self, path: str, **kw: Any) -> Any: ...


def to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_ts(value: str) -> datetime:
    return to_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))


@dataclass(frozen=True)
class SlotDef:
    slot_id: str | None
    doctor_id: str
    department_id: str | None
    department_code: str
    start: datetime
    end: datetime | None

    @classmethod
    def from_api(cls, d: dict) -> SlotDef:
        return cls(slot_id=d.get("id"), doctor_id=str(d["doctor_id"]), department_id=d.get("department_id"),
                   department_code=(d.get("department_code") or "").upper(), start=parse_ts(d["start"]),
                   end=parse_ts(d["end"]) if d.get("end") else None)

    def out(self) -> dict:
        return {"slot_id": self.slot_id, "doctor_id": self.doctor_id, "department_code": self.department_code,
                "start": self.start.isoformat(), "end": self.end.isoformat() if self.end else None}


class SlotCatalog:
    """Reads slot definitions from doctor-staff (``GET /v1/slots``) with a 60 s in-process cache.

    Doctor-staff only returns non-blocked slots, so "exists in the catalog" == "exists and not blocked".
    """

    def __init__(self, ttl: float = CACHE_TTL_SECONDS) -> None:
        self.ttl = ttl
        self._cache: dict[tuple, tuple[float, list[SlotDef]]] = {}

    def clear(self) -> None:
        self._cache.clear()

    async def slots(self, source: SlotSource, *, day: date, department: str | None = None,
                    doctor_id: str | None = None) -> list[SlotDef]:
        key = (day.isoformat(), (department or "").upper(), doctor_id or "")
        hit = self._cache.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        params = {"date": day.isoformat()}
        if department:
            params["department"] = department.upper()
        if doctor_id:
            params["doctor_id"] = doctor_id
        body = await source.get("/v1/slots", params=params)
        items = [SlotDef.from_api(d) for d in (body or {}).get("items", [])]
        if len(self._cache) > 5000:
            self._cache.clear()
        self._cache[key] = (now, items)
        return items

    async def find(self, source: SlotSource, doctor_id: str, start: datetime) -> SlotDef | None:
        start = to_utc(start)
        for sd in await self.slots(source, day=start.date(), doctor_id=doctor_id):
            if sd.doctor_id == doctor_id and sd.start == start:
                return sd
        return None


def free_slots(defs: Iterable[SlotDef], booked: set[tuple[str, datetime]]) -> list[SlotDef]:
    """Slot definitions minus active bookings (doctor_id, slot_start)."""
    return [d for d in defs if (d.doctor_id, d.start) not in booked]


def wait_stats(waits_ms: list[float]) -> dict:
    if not waits_ms:
        return {"wait_p50_ms": None, "wait_avg_ms": None}
    return {"wait_p50_ms": round(statistics.median(waits_ms), 1),
            "wait_avg_ms": round(sum(waits_ms) / len(waits_ms), 1)}


def no_show_rate(no_shows: int, total: int) -> float:
    return round(no_shows / total, 4) if total else 0.0
