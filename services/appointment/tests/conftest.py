import uuid
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app.main import Settings, create_app
from sh_common.errors import DependencyUnavailable
from sh_common.models import Outbox
from sh_common.pytest_support import service_client


class FakeDoctorStaff:
    """Stands in for sh_common.http.ServiceClient -> doctor-staff ``GET /v1/slots`` (non-blocked slots only)."""

    def __init__(self) -> None:
        self.slots: list[dict] = []
        self.down = False
        self.calls = 0

    def add_day(self, doctor_id: str, dept: str, day: date, n: int = 4, blocked: set[int] = frozenset()) -> list[str]:
        out = []
        for i in range(n):
            start = datetime.combine(day, time(9), tzinfo=UTC) + timedelta(minutes=15 * i)
            self.slots.append({"id": str(uuid.uuid4()), "doctor_id": doctor_id, "department_id": str(uuid.uuid4()),
                               "department_code": dept, "start": start.isoformat(),
                               "end": (start + timedelta(minutes=15)).isoformat(), "blocked": i in blocked,
                               "display_status": "free"})
            out.append(start.isoformat())
        return out

    async def get(self, path: str, params: dict | None = None, **kw):
        assert path == "/v1/slots"
        self.calls += 1
        if self.down:
            raise DependencyUnavailable("doctor-staff-service unavailable")
        p = params or {}
        items = [s for s in self.slots if not s["blocked"]
                 and (not p.get("date") or s["start"][:10] == p["date"])
                 and (not p.get("doctor_id") or s["doctor_id"] == p["doctor_id"])
                 and (not p.get("department") or s["department_code"] == p["department"])]
        return {"items": items}


@pytest.fixture(scope="session")
def fake_ds() -> FakeDoctorStaff:
    return FakeDoctorStaff()


@pytest.fixture(scope="session")
async def client(fake_ds):
    async with service_client(create_app, Settings, "appointment-service", "t_appointment",
                              MAINTENANCE_INTERVAL_SECONDS="3600") as c:
        c.app.state.ctx.extra["doctor_staff"] = fake_ds
        yield c


@pytest.fixture
def outbox(client):
    async def _rows(event_type: str) -> list[dict]:
        async with client.app.state.ctx.db.sessionmaker() as s:
            rows = (await s.execute(select(Outbox).where(Outbox.event_type == event_type))).scalars().all()
            return [r.payload for r in rows]
    return _rows
