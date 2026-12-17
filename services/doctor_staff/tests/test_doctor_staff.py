"""DOC-1 tests: departments, doctors, schedules, slot generation, blocking; RBAC; events."""

import uuid
from datetime import date, time, timedelta

from app.domain import ScheduleRule, generate_slot_times
from sh_common.outbox import build_envelope
from sh_common.testing import auth

ADMIN = auth("admin")


def test_generate_slot_times_unit():
    monday = date(2026, 12, 21)
    rules = [ScheduleRule(0, time(9), time(10), 15)]
    slots = generate_slot_times(rules, monday, monday + timedelta(days=6))
    assert len(slots) == 4
    assert slots[0][0].hour == 9 and slots[-1][1].hour == 10


async def test_doc1_flow(client):
    r = await client.post("/v1/departments", json={"code": "DERM", "name": "Dermatology"}, headers=ADMIN)
    assert r.status_code == 201, r.text
    r = await client.get("/v1/departments")
    assert r.status_code == 200 and any(d["code"] == "DERM" for d in r.json()["items"])

    r = await client.post("/v1/doctors", json={"name": "Dr Synthetic Skin", "department_code": "DERM"},
                          headers=ADMIN)
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    monday = date(2026, 12, 21)
    r = await client.put(f"/v1/doctors/{doc_id}/schedule",
                         json=[{"weekday": 0, "start_time": "09:00", "end_time": "11:00", "slot_minutes": 15}],
                         headers=ADMIN)
    assert r.status_code == 200
    r = await client.post("/v1/slots/generate", json={"doctor_id": doc_id, "from_date": str(monday),
                                                     "to_date": str(monday + timedelta(days=6))}, headers=ADMIN)
    assert r.json()["created"] == 8
    # idempotent
    r = await client.post("/v1/slots/generate", json={"doctor_id": doc_id, "from_date": str(monday),
                                                     "to_date": str(monday + timedelta(days=6))}, headers=ADMIN)
    assert r.json()["created"] == 0

    r = await client.get("/v1/slots", params={"department": "derm", "date": str(monday)}, headers=auth("patient"))
    items = r.json()["items"]
    assert len(items) == 8 and items[0]["department_code"] == "DERM"

    slot_id = items[0]["id"]
    r = await client.put(f"/v1/slots/{slot_id}/block", json={"blocked": True, "reason": "leave"},
                         headers=auth("receptionist"))
    assert r.status_code == 200
    r = await client.get("/v1/slots", params={"department": "DERM", "date": str(monday)}, headers=ADMIN)
    assert len(r.json()["items"]) == 7

    # event handler marks slot booked (display only)
    env = build_envelope("AppointmentBooked", {
        "appointment_id": str(uuid.uuid4()), "patient_id": str(uuid.uuid4()), "doctor_id": doc_id,
        "department_code": "DERM", "slot_start": items[1]["start"], "channel": "portal"})
    consumer = client.app.state.ctx.consumer
    assert await consumer.handle(env) == "processed"
    assert await consumer.handle(env) == "duplicate"
    r = await client.get(f"/v1/doctors/{doc_id}/slots", params={"date": str(monday)}, headers=ADMIN)
    assert [s for s in r.json()["items"] if s["id"] == items[1]["id"]][0]["display_status"] == "booked"


async def test_rbac(client):
    r = await client.post("/v1/departments", json={"code": "XX", "name": "Nope"}, headers=auth("patient"))
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert r.headers.get("x-correlation-id")
    r = await client.get("/v1/doctors")
    assert r.status_code == 401
    r = await client.get("/v1/doctors", headers={"Authorization": "Bearer forged.token.value"})
    assert r.status_code == 401


async def test_health(client):
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200
