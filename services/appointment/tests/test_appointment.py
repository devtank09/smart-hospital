"""APP-1..3 tests: free-slot search, booking (T1 race), idempotency, RBAC/patient scope, reschedule,
cancel + waiting-list offer (T14), check-in, walk-in, consultation start, no-show, stats."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from app.domain import SlotDef, free_slots, no_show_rate, wait_stats
from sh_common.testing import auth

REC = auth("receptionist")
ADMIN = auth("admin")
DOC = auth("doctor")


def _day(offset: int):
    return (datetime.now(UTC) + timedelta(days=offset)).date()


def _patient():
    pid = str(uuid.uuid4())
    return pid, auth("patient", patient_id=pid)


def test_domain_units():
    start = datetime(2027, 1, 4, 9, tzinfo=UTC)
    defs = [SlotDef(None, "d1", None, "GEN", start + timedelta(minutes=15 * i), None) for i in range(3)]
    assert len(free_slots(defs, {("d1", start)})) == 2
    assert wait_stats([]) == {"wait_p50_ms": None, "wait_avg_ms": None}
    assert wait_stats([100, 200, 600]) == {"wait_p50_ms": 200, "wait_avg_ms": 300}
    assert no_show_rate(1, 4) == 0.25 and no_show_rate(0, 0) == 0.0


async def test_search_book_and_t1_race(client, fake_ds, outbox):
    doc = str(uuid.uuid4())
    day = _day(10)
    starts = fake_ds.add_day(doc, "CARD", day, n=4, blocked={3})

    r = await client.get("/v1/appointments/slots", params={"department": "card", "date": str(day)},
                         headers=REC)
    assert r.status_code == 200, r.text
    assert [s["start"] for s in r.json()["items"]] == starts[:3]
    calls = fake_ds.calls
    await client.get("/v1/appointments/slots", params={"department": "CARD", "date": str(day)}, headers=REC)
    assert fake_ds.calls == calls  # 60 s in-process cache

    # T1: 20 parallel bookings of the same slot -> exactly 1 x 201, 19 x 409 DB_CONFLICT
    async def one():
        pid = str(uuid.uuid4())
        return await client.post("/v1/appointments", json={"patient_id": pid, "doctor_id": doc,
                                                          "slot_start": starts[0], "channel": "portal"},
                                 headers=auth("patient", patient_id=pid))

    results = await asyncio.gather(*[one() for _ in range(20)])
    codes = sorted(r.status_code for r in results)
    assert codes == [201] + [409] * 19, codes
    assert all(r.json()["error"]["code"] == "DB_CONFLICT" for r in results if r.status_code == 409)
    won = next(r.json() for r in results if r.status_code == 201)
    assert won["code"].startswith("A-") and won["department_code"] == "CARD" and won["status"] == "booked"
    booked_events = [e for e in await outbox("AppointmentBooked") if e["data"]["appointment_id"] == won["id"]]
    assert len(booked_events) == 1 and booked_events[0]["data"]["channel"] == "portal"
    assert booked_events[0]["patient_ref"] and booked_events[0]["producer"] == "appointment-service"

    # booked slot no longer free
    r = await client.get("/v1/appointments/slots", params={"doctor_id": doc, "date": str(day)}, headers=REC)
    assert starts[0] not in [s["start"] for s in r.json()["items"]]

    # blocked slot rejected
    pid, ph = _patient()
    r = await client.post("/v1/appointments", json={"patient_id": pid, "doctor_id": doc, "slot_start": starts[3]},
                          headers=ph)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_idempotency_and_scope(client, fake_ds):
    doc = str(uuid.uuid4())
    starts = fake_ds.add_day(doc, "ENT", _day(11), n=2)
    pid, ph = _patient()
    body = {"patient_id": pid, "doctor_id": doc, "slot_start": starts[0]}
    key = {"Idempotency-Key": f"k-{uuid.uuid4()}"}
    r1 = await client.post("/v1/appointments", json=body, headers={**ph, **key})
    r2 = await client.post("/v1/appointments", json=body, headers={**ph, **key})
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"] and r2.headers.get("idempotent-replay") == "true"

    # patient cannot book for another patient
    other = str(uuid.uuid4())
    r = await client.post("/v1/appointments", json={**body, "patient_id": other, "slot_start": starts[1]},
                          headers=ph)
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    # ... nor read someone else's appointment
    _, other_h = _patient()
    assert (await client.get(f"/v1/appointments/{r1.json()['id']}", headers=other_h)).status_code == 403
    r = await client.get(f"/v1/appointments/{r1.json()['id']}", headers=ph)
    assert r.status_code == 200 and r.json()["patient_id"] == pid

    # list: patient sees only own; pagination envelope
    r = await client.get("/v1/appointments", headers=ph)
    j = r.json()
    assert r.status_code == 200 and j["total"] == 1 and j["page"] == 1 and j["page_size"] == 20
    assert (await client.get("/v1/appointments", params={"patient_id": other}, headers=ph)).status_code == 403
    r = await client.get("/v1/appointments", params={"doctor_id": doc}, headers=DOC)
    assert r.json()["total"] == 1

    # concierge agent (system) books with channel=agent
    r = await client.post("/v1/appointments", json={"patient_id": other, "doctor_id": doc, "slot_start": starts[1],
                                                   "channel": "agent"},
                          headers=auth("system", agent="concierge"))
    assert r.status_code == 201 and r.json()["channel"] == "agent"

    # roles: doctor cannot book; anonymous rejected
    assert (await client.post("/v1/appointments", json=body, headers=DOC)).status_code == 403
    assert (await client.post("/v1/appointments", json=body)).status_code == 401


async def test_reschedule_cancel_waitlist_offer_t14(client, fake_ds, outbox):
    doc = str(uuid.uuid4())
    day = _day(12)
    starts = fake_ds.add_day(doc, "ORTH", day, n=3)
    pid, ph = _patient()
    a = (await client.post("/v1/appointments", json={"patient_id": pid, "doctor_id": doc, "slot_start": starts[0]},
                           headers=ph)).json()

    # reschedule with optimistic version
    r = await client.put(f"/v1/appointments/{a['id']}", json={"slot_start": starts[1], "version": 99}, headers=ph)
    assert r.status_code == 409 and r.json()["error"]["code"] == "DB_CONFLICT"
    r = await client.put(f"/v1/appointments/{a['id']}", json={"slot_start": starts[1], "version": 1}, headers=ph)
    assert r.status_code == 200, r.text
    assert r.json()["slot_start"] == starts[1] and r.json()["version"] == 2
    ev = [e for e in await outbox("AppointmentRescheduled") if e["data"]["appointment_id"] == a["id"]]
    assert ev and ev[0]["data"]["old_slot_start"].startswith(starts[0][:19])

    # waiting list entry for ORTH on that day
    wpid, wph = _patient()
    r = await client.post("/v1/waiting-list", json={"patient_id": wpid, "department_code": "orth",
                                                    "preferred_date": str(day)}, headers=wph)
    assert r.status_code == 201 and r.json()["status"] == "waiting"
    wl_id = r.json()["id"]

    # cancel -> slot released -> offered to the waiting list (T14)
    r = await client.post(f"/v1/appointments/{a['id']}/cancel", json={"reason": "travel"}, headers=ph)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert r.json()["waitlist_offer_id"] == wl_id
    assert [e for e in await outbox("AppointmentCancelled") if e["data"]["appointment_id"] == a["id"]]
    offers = [e for e in await outbox("WaitlistSlotOffered") if e["data"]["waitlist_id"] == wl_id]
    assert len(offers) == 1 and offers[0]["data"]["slot_start"].startswith(starts[1][:19])
    exp = datetime.fromisoformat(offers[0]["data"]["offer_expires_at"].replace("Z", "+00:00"))
    assert timedelta(minutes=29) < exp - datetime.now(UTC) <= timedelta(minutes=30)

    # cancelling twice is a conflict
    assert (await client.post(f"/v1/appointments/{a['id']}/cancel", headers=ph)).status_code == 409

    # waiting patient accepts the offer -> booked
    assert (await client.post(f"/v1/waiting-list/{wl_id}/accept", headers=ph)).status_code == 403
    r = await client.post(f"/v1/waiting-list/{wl_id}/accept", headers=wph)
    assert r.status_code == 201, r.text
    assert r.json()["patient_id"] == wpid and r.json()["slot_start"] == starts[1]
    r = await client.get("/v1/waiting-list", headers=wph)
    assert r.json()["items"][0]["status"] == "accepted"


async def test_checkin_start_noshow_walkin_stats(client, fake_ds, outbox):
    doc = str(uuid.uuid4())
    day = _day(13)
    starts = fake_ds.add_day(doc, "PEDS", day, n=2)
    pid, ph = _patient()
    a = (await client.post("/v1/appointments", json={"patient_id": pid, "doctor_id": doc, "slot_start": starts[0]},
                           headers=REC)).json()
    assert a["channel"] == "reception"
    assert (await client.post(f"/v1/appointments/{a['id']}/checkin", headers=ph)).status_code == 403
    r = await client.post(f"/v1/appointments/{a['id']}/checkin", headers=REC)
    assert r.status_code == 200 and r.json()["status"] == "checked_in"
    ev = [e for e in await outbox("PatientCheckedIn") if e["data"]["appointment_id"] == a["id"]]
    assert len(ev) == 1 and ev[0]["data"]["type"] == "scheduled" and ev[0]["data"]["department_code"] == "PEDS"

    r = await client.post(f"/v1/appointments/{a['id']}/start", headers=DOC)
    assert r.status_code == 200 and r.json()["wait_ms"] >= 0
    assert (await client.post(f"/v1/appointments/{a['id']}/start", headers=DOC)).status_code == 409

    b = (await client.post("/v1/appointments", json={"patient_id": pid, "doctor_id": doc, "slot_start": starts[1]},
                           headers=REC)).json()
    r = await client.post(f"/v1/appointments/{b['id']}/no-show", headers=REC)
    assert r.status_code == 200 and r.json()["status"] == "no_show"
    assert [e for e in await outbox("AppointmentNoShow") if e["data"]["appointment_id"] == b["id"]]

    # walk-in: created already checked in
    wpid = str(uuid.uuid4())
    r = await client.post("/v1/appointments/walk-in", json={"patient_id": wpid, "department_code": "gen"},
                          headers=REC)
    assert r.status_code == 201, r.text
    w = r.json()
    assert w["type"] == "walk_in" and w["status"] == "checked_in" and w["slot_start"] is None
    ev = [e for e in await outbox("PatientCheckedIn") if e["data"]["appointment_id"] == w["id"]]
    assert ev and ev[0]["data"]["type"] == "walk_in" and ev[0]["data"]["doctor_id"] is None

    # stats: aggregate, no patient data
    r = await client.get("/v1/stats/waits", params={"date": str(day)}, headers=ADMIN)
    assert r.status_code == 200
    peds = next(i for i in r.json()["items"] if i["department_code"] == "PEDS")
    assert peds["booked"] == 2 and peds["no_shows"] == 1 and peds["no_show_rate"] == 0.5
    assert peds["consultations"] == 1 and peds["wait_p50_ms"] is not None
    assert pid not in r.text
    assert (await client.get("/v1/stats/waits", headers=REC)).status_code == 403
    assert (await client.get("/v1/stats/waits", headers=auth("system"))).status_code == 200


async def test_doctor_staff_down(client, fake_ds):
    fake_ds.down = True
    try:
        r = await client.get("/v1/appointments/slots", params={"department": "NEURO", "date": str(_day(20))},
                             headers=REC)
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "DEP_UNAVAILABLE" and r.json()["error"]["correlation_id"]
    finally:
        fake_ds.down = False


async def test_offer_expiry_loop(client, fake_ds, outbox):
    from sqlalchemy import update

    from app.db_models import WaitingList
    from app.handlers import expire_offers_once

    doc = str(uuid.uuid4())
    day = _day(14)
    starts = fake_ds.add_day(doc, "DERM", day, n=1)
    pid, ph = _patient()
    a = (await client.post("/v1/appointments", json={"patient_id": pid, "doctor_id": doc, "slot_start": starts[0]},
                           headers=ph)).json()
    w1 = (await client.post("/v1/waiting-list", json={"patient_id": pid, "department_code": "DERM"},
                            headers=ph)).json()
    p2, ph2 = _patient()
    w2 = (await client.post("/v1/waiting-list", json={"patient_id": p2, "department_code": "DERM"},
                            headers=ph2)).json()
    await client.post(f"/v1/appointments/{a['id']}/cancel", headers=ph)
    ctx = client.app.state.ctx
    async with ctx.db.sessionmaker() as s:
        await s.execute(update(WaitingList).where(WaitingList.id == uuid.UUID(w1["id"]))
                        .values(offer_expires_at=datetime.now(UTC) - timedelta(minutes=1)))
        await s.commit()
    assert await expire_offers_once(ctx) >= 1
    assert (await client.post(f"/v1/waiting-list/{w1['id']}/accept", headers=ph)).status_code == 409
    assert [e for e in await outbox("WaitlistSlotOffered") if e["data"]["waitlist_id"] == w2["id"]]


async def test_health(client):
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200
