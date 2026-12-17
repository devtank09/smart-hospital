"""NOT-1 tests: scheduling, T13 duplicates, reschedule/cancel, ADR-014 critical alert, sender (T3), retries,
no contact details in payloads or logs."""

import asyncio
import io
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.db_models import Notification
from app.domain import check_payload, mask, reminder_schedule, render, retry_delay
from app.sender import MockProvider, run_once
from sh_common.logging import JsonFormatter
from sh_common.models import FailedWork
from sh_common.outbox import build_envelope
from sh_common.testing import assert_no_pii, auth

RAW_PHONE = "+15550009876"
RAW_EMAIL = "synthetic.person@example.test"


class FakeResolver:
    def __init__(self) -> None:
        self.calls = 0

    async def resolve(self, patient_id: str) -> dict:
        self.calls += 1
        return {"sms": RAW_PHONE, "email": RAW_EMAIL}  # deliberately raw: the service must mask


class FlakyProvider(MockProvider):
    def __init__(self) -> None:
        super().__init__(0)
        self.fail = True

    async def send(self, n, body, to):
        if self.fail:
            raise RuntimeError("boom")
        await super().send(n, body, to)


def _ctx(client):
    return client.app.state.ctx


def _install(client, provider=None):
    ctx = _ctx(client)
    ctx.extra["contact_resolver"] = FakeResolver()
    ctx.extra["provider"] = provider or MockProvider(0)
    return ctx


async def _rows(client, **where) -> list[Notification]:
    async with _ctx(client).db.sessionmaker() as s:
        q = select(Notification)
        for k, v in where.items():
            q = q.where(getattr(Notification, k) == v)
        return list((await s.execute(q.order_by(Notification.due_at))).scalars().all())


def _booked(aid, pid, slot):
    return build_envelope("AppointmentBooked", {
        "appointment_id": aid, "patient_id": pid, "doctor_id": str(uuid.uuid4()), "department_code": "GEN",
        "slot_start": slot.isoformat(), "channel": "portal"}, patient_id=pid)


def test_domain_rules():
    now = datetime(2026, 12, 17, 9, tzinfo=UTC)
    assert [n for n, _ in reminder_schedule(now + timedelta(days=2), now)] == ["reminder_24h", "reminder_2h"]
    assert [n for n, _ in reminder_schedule(now + timedelta(hours=5), now)] == ["reminder_2h"]
    assert reminder_schedule(now + timedelta(hours=1), now) == []
    assert [retry_delay(i).total_seconds() / 60 for i in range(1, 6)] == [1, 2, 4, 8, 16]
    assert retry_delay(6) is None
    assert check_payload({"appointment_id": "a", "phone": "x"}) and not check_payload({"order_id": "o"})
    assert mask(RAW_PHONE).endswith("876") and RAW_PHONE not in mask(RAW_PHONE)
    assert render("Order {{ order_id }}", {"order_id": "o1"}) == "Order o1"


async def test_booking_schedules_and_t13_duplicates(client):
    aid, pid = str(uuid.uuid4()), str(uuid.uuid4())
    slot = (datetime.now(UTC) + timedelta(days=3)).replace(microsecond=0)
    env = _booked(aid, pid, slot)
    consumer = _ctx(client).consumer
    assert await consumer.handle(env) == "processed"
    rows = await _rows(client, source_ref=aid)
    by_key = {r.idempotency_key: r for r in rows}
    assert set(by_key) == {f"appt:{aid}:confirmed", f"appt:{aid}:reminder_24h", f"appt:{aid}:reminder_2h"}
    assert by_key[f"appt:{aid}:reminder_24h"].due_at == slot - timedelta(hours=24)
    assert by_key[f"appt:{aid}:reminder_2h"].due_at == slot - timedelta(hours=2)
    assert by_key[f"appt:{aid}:confirmed"].due_at <= datetime.now(UTC)
    assert all(r.status == "scheduled" and r.channel == "sms" for r in rows)

    # T13: the same event redelivered, and a re-published copy with a new event_id -> no new rows
    assert await consumer.handle(env) == "duplicate"
    assert await consumer.handle(_booked(aid, pid, slot)) == "processed"
    assert len(await _rows(client, source_ref=aid)) == 3

    # slot already close: only the 2h reminder is skipped too
    aid2 = str(uuid.uuid4())
    await consumer.handle(_booked(aid2, pid, datetime.now(UTC) + timedelta(hours=1)))
    assert [r.idempotency_key for r in await _rows(client, source_ref=aid2)] == [f"appt:{aid2}:confirmed"]


async def test_reschedule_and_cancel(client):
    aid, pid, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    slot = datetime.now(UTC) + timedelta(days=3)
    consumer = _ctx(client).consumer
    await consumer.handle(_booked(aid, pid, slot))
    new_slot = (slot + timedelta(days=2)).replace(microsecond=0)
    env = build_envelope("AppointmentRescheduled", {
        "appointment_id": aid, "patient_id": pid, "doctor_id": doc, "old_slot_start": slot.isoformat(),
        "new_slot_start": new_slot.isoformat()}, patient_id=pid)
    assert await consumer.handle(env) == "processed"
    rows = await _rows(client, source_ref=aid)
    old = [r for r in rows if r.idempotency_key in (f"appt:{aid}:reminder_24h", f"appt:{aid}:reminder_2h")]
    assert {r.status for r in old} == {"cancelled"}
    new = [r for r in rows if r.idempotency_key.endswith(env["event_id"])]
    assert len(new) == 3 and all(r.status == "scheduled" for r in new)
    assert {r.due_at for r in new if "reminder" in r.idempotency_key} == {
        new_slot - timedelta(hours=24), new_slot - timedelta(hours=2)}

    env = build_envelope("AppointmentCancelled", {"appointment_id": aid, "patient_id": pid, "doctor_id": doc,
                                                  "slot_start": new_slot.isoformat()}, patient_id=pid)
    assert await consumer.handle(env) == "processed"
    rows = await _rows(client, source_ref=aid)
    pending = [r for r in rows if r.status == "scheduled"]
    assert [r.template_code for r in pending] == ["appt_cancelled"]


async def test_critical_alert_adr014(client):
    doctor = str(uuid.uuid4())
    env = build_envelope("CriticalLabValueDetected", {
        "alert_id": str(uuid.uuid4()), "order_id": str(uuid.uuid4()), "patient_id": str(uuid.uuid4()),
        "ordering_doctor_id": doctor, "test_code": "K", "flag": "critical_high", "value": 7.1})
    assert await _ctx(client).consumer.handle(env) == "processed"
    key = f"critical:{env['event_id']}"
    [row] = await _rows(client, idempotency_key=key)
    assert row.channel == "in_app" and row.recipient_type == "staff" and row.recipient_id == doctor
    assert row.due_at <= datetime.now(UTC) and "value" not in row.payload

    # Lab Results Agent notify_doctor with the same key -> existing row, 200
    r = await client.post("/v1/notifications", headers={**auth("system", agent="lab-results"),
                                                        "idempotency-key": key},
                          json={"recipient_type": "staff", "recipient_id": doctor, "channel": "in_app",
                                "template_code": "critical_lab_doctor", "payload": {"order_id": "x"}})
    assert r.status_code == 200, r.text
    assert r.json()["id"] == str(row.id)

    _install(client)
    await run_once(_ctx(client))
    r = await client.get("/v1/notifications", params={"recipient_id": doctor},
                         headers=auth("doctor", staff_id=doctor))
    items = r.json()["items"]
    assert len(items) == 1 and items[0]["status"] == "sent" and items[0]["template_code"] == "critical_lab_doctor"
    r = await client.get("/v1/notifications", params={"recipient_id": doctor}, headers=auth("doctor"))
    assert r.status_code == 403


async def test_post_notification_api(client):
    body = {"idempotency_key": f"test:{uuid.uuid4()}", "recipient_type": "staff", "recipient_id": "role:nurse",
            "template_code": "stock_low", "payload": {"drug_id": "D1", "category": "c", "level": 1,
                                                       "reorder_level": 5}}
    r = await client.post("/v1/notifications", json=body, headers=auth("nurse"))
    assert r.status_code == 201 and r.json()["channel"] == "in_app"
    nid = r.json()["id"]
    assert (await client.post("/v1/notifications", json=body, headers=auth("system"))).status_code == 200
    r = await client.get(f"/v1/notifications/{nid}", headers=auth("admin"))
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    r = await client.get("/v1/notifications", params={"recipient_id": "role:nurse"}, headers=auth("nurse"))
    assert nid in [i["id"] for i in r.json()["items"]]
    bad = dict(body, idempotency_key="test:bad", payload={"phone": RAW_PHONE})
    assert (await client.post("/v1/notifications", json=bad, headers=auth("system"))).status_code == 422
    assert (await client.post("/v1/notifications", json=body, headers=auth("patient"))).status_code == 403
    pid = str(uuid.uuid4())
    r = await client.get("/v1/notifications", params={"recipient_id": str(uuid.uuid4())},
                         headers=auth("patient", patient_id=pid))
    assert r.status_code == 403
    r = await client.get("/v1/notifications", headers=auth("patient", patient_id=pid))
    assert r.status_code == 200 and r.json()["items"] == []


async def test_sender_sends_once_and_masks_contacts(client):
    ctx = _install(client)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(handler)
    try:
        aid, pid = str(uuid.uuid4()), str(uuid.uuid4())
        await ctx.consumer.handle(_booked(aid, pid, datetime.now(UTC) + timedelta(days=3)))
        # T3 semantics: two concurrent runs (e.g. two replicas / a restart) -> sent exactly once
        await asyncio.gather(run_once(ctx), run_once(ctx))
        await run_once(ctx)
        sent = [o for o in ctx.extra["provider"].outbox if o["template_code"] == "appt_confirmed"
                and aid in o["body"]]
        assert len(sent) == 1
        assert sent[0]["to"] != RAW_PHONE and sent[0]["to"].endswith("876")
        [conf] = await _rows(client, idempotency_key=f"appt:{aid}:confirmed")
        assert conf.status == "sent" and conf.attempts == 1
        reminders = await _rows(client, source_ref=aid, status="scheduled")
        assert len(reminders) == 2  # not due yet
        # reminder becomes due (simulate time passing) -> sent once
        await run_once(ctx, now=datetime.now(UTC) + timedelta(days=2, hours=1))
        assert len(await _rows(client, source_ref=aid, status="sent")) == 2
        r = await client.get("/mock/outbox", headers=auth("admin"))
        assert r.status_code == 200 and any(aid in o["body"] for o in r.json()["items"])
        rows = await _rows(client, source_ref=aid)
        db_text = " ".join(str(r.payload) for r in rows)
    finally:
        logging.getLogger().removeHandler(handler)
    assert_no_pii(stream.getvalue() + db_text + r.text, [RAW_PHONE, RAW_EMAIL, pid])


async def test_retry_backoff_then_failed_work(client):
    provider = FlakyProvider()
    ctx = _install(client, provider)
    # only this test's row should be due: push everything else into the future
    async with ctx.db.sessionmaker() as s:
        await s.execute(update(Notification).where(Notification.status == "scheduled")
                        .values(status="cancelled"))
        await s.commit()
    pid = str(uuid.uuid4())
    inv = build_envelope("InvoiceGenerated", {"invoice_id": str(uuid.uuid4()), "patient_id": pid,
                                              "amount": 1200.0, "type": "ipd"}, patient_id=pid)
    await ctx.consumer.handle(inv)
    key = f"inv:{inv['data']['invoice_id']}:ready"
    now = datetime.now(UTC)
    for i, minutes in enumerate([1, 2, 4, 8, 16], start=1):
        assert await run_once(ctx, now=now) == 0
        [row] = await _rows(client, idempotency_key=key)
        assert row.attempts == i and row.status == "scheduled" and row.last_error_code == "DEP_UNAVAILABLE"
        assert row.due_at == now + timedelta(minutes=minutes)
        assert await run_once(ctx, now=now + timedelta(minutes=minutes) - timedelta(seconds=1)) == 0
        now = now + timedelta(minutes=minutes)
    await run_once(ctx, now=now)
    [row] = await _rows(client, idempotency_key=key)
    assert row.status == "failed" and row.attempts == 6
    async with ctx.db.sessionmaker() as s:
        fw = (await s.execute(select(FailedWork).where(FailedWork.ref == str(row.id)))).scalar_one()
    assert fw.kind == "notification" and fw.error_code == "DEP_UNAVAILABLE"

    # a later payment receipt is routed to the invoice's patient and delivered once the provider recovers
    provider.fail = False
    pay = build_envelope("PaymentReceived", {"invoice_id": inv["data"]["invoice_id"],
                                             "payment_id": str(uuid.uuid4()), "amount": 1200.0})
    await ctx.consumer.handle(pay)
    assert await run_once(ctx) == 1
    [receipt] = await _rows(client, idempotency_key=f"pay:{pay['data']['payment_id']}:receipt")
    assert receipt.status == "sent" and receipt.recipient_id == pid and receipt.channel == "email"


async def test_other_handlers(client):
    consumer = _ctx(client).consumer
    pid, adm = str(uuid.uuid4()), str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    events = [
        build_envelope("PatientAdmitted", {"admission_id": adm, "patient_id": pid, "bed_id": "b",
                                           "ward_code": "ICU", "ward_type": "icu", "admitted_at": now}),
        build_envelope("PatientDischarged", {"admission_id": adm, "patient_id": pid, "bed_id": "b",
                                             "discharged_at": now, "bed_days": 2, "ward_type": "icu"}),
        build_envelope("StockBelowReorderLevel", {"drug_id": "DRG-1", "category": "antibiotic", "level": 3,
                                                  "reorder_level": 10}),
        build_envelope("LabResultReady", {"order_id": "o-1", "patient_id": pid, "ordering_doctor_id": "doc-1",
                                          "result_ref": "r-1", "abnormal": True, "test_codes": ["CBC"]}),
        build_envelope("WaitlistSlotOffered", {"waitlist_id": "w-1", "patient_id": pid, "slot_start": now,
                                               "doctor_id": "doc-1", "offer_expires_at": now}),
    ]
    for e in events:
        assert await consumer.handle(e) == "processed"
    rows = await _rows(client, recipient_id=pid)
    assert {r.template_code for r in rows} == {"admission_notice", "discharge_instructions", "waitlist_offer"}
    [stock] = await _rows(client, recipient_id="role:pharmacist")
    assert stock.channel == "in_app" and stock.template_code == "stock_low"
    [res] = await _rows(client, recipient_id="doc-1")
    assert res.template_code == "result_ready" and res.channel == "in_app"
    r = await client.get("/v1/notifications", params={"recipient_id": "role:pharmacist"},
                         headers=auth("pharmacist"))
    assert len(r.json()["items"]) == 1
