"""PAT-1 / PAT-2 tests: registration, duplicates (T12), own-record scope (T2), minimal view, contacts, events."""

import logging
import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app.domain import dedup_key, format_mrn, normalize_phone
from sh_common.auth import public
from sh_common.logging import JsonFormatter
from sh_common.models import AuditLog, Outbox
from sh_common.privacy import patient_ref
from sh_common.testing import assert_no_pii, auth

REC = auth("receptionist")
CONSENTS = [{"type": "treatment", "granted": True}, {"type": "data_processing", "granted": True},
            {"type": "reminders", "granted": False}]


def _body(**kw):
    b = {"first_name": "Zorblat", "last_name": "Quenzwick", "dob": "1984-03-09", "sex": "female",
         "phone": "+91 98765 43210", "email": "zorblat.q@example.test", "address": "42 Synthetic Lane",
         "insurance_provider": "SynthCare", "insurance_id": "INS-SYN-777", "consents": CONSENTS}
    b.update(kw)
    return b


async def _register(client, **kw):
    r = await client.post("/v1/patients", json=_body(**kw), headers=REC)
    assert r.status_code == 201, r.text
    return r.json()


async def _db(client):
    return client.app.state.ctx.db.sessionmaker()


def test_domain_units():
    assert normalize_phone("098765 43210") == "+919876543210"
    assert normalize_phone("0044 20-7946-0000") == "+442079460000"
    assert normalize_phone("(555) 0100", "+1") == "+15550100"
    with pytest.raises(ValueError):
        normalize_phone("abc")
    assert format_mrn(123) == "MRN-000123"
    k1 = dedup_key(" Ann ", "LEE", date(2000, 1, 1), "+15550100", "k")
    assert k1 == dedup_key("ann", "lee", date(2000, 1, 1), "+15550100", "k")


def test_every_route_declares_roles():
    from app.api import router

    for route in router.routes:
        deps = [d.call for d in route.dependant.dependencies]
        assert any(getattr(d, "__sh_roles__", None) or getattr(d, "__sh_public__", False) for d in deps), route.path
    assert getattr(public(), "__sh_public__", False)


async def test_register_event_and_duplicate(client):
    p = await _register(client)
    assert p["mrn"].startswith("MRN-") and len(p["mrn"]) == 10
    assert p["phone"] == "+919876543210"
    async with await _db(client) as s:
        ev = (await s.execute(select(Outbox).where(Outbox.event_type == "PatientRegistered"))).scalars().all()
        mine = [e for e in ev if e.payload["data"]["patient_id"] == p["id"]]
        assert len(mine) == 1 and mine[0].topic == "patient-events" and mine[0].status == "pending"
        assert mine[0].payload["data"] == {"patient_id": p["id"], "mrn": p["mrn"]}
        assert mine[0].payload["patient_ref"] == patient_ref(p["id"])
        rows = (await s.execute(select(AuditLog).where(AuditLog.resource_id == p["id"],
                                                       AuditLog.action == "create"))).scalars().all()
        assert len(rows) == 1

    # T12: same person, differently formatted name/phone -> 409 with existing id
    r = await client.post("/v1/patients", json=_body(first_name="  zorblat ", last_name="QUENZWICK",
                                                     phone="09876543210"), headers=REC)
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "PATIENT_DUPLICATE"
    assert {"field": "patient_id", "patient_id": p["id"], "issue": "duplicate"} in err["details"]

    p2 = await _register(client, phone="+919876543299")
    assert int(p2["mrn"][4:]) == int(p["mrn"][4:]) + 1


async def test_consents_required_and_validation(client):
    r = await client.post("/v1/patients", json=_body(phone="+911111111111",
                                                     consents=[{"type": "treatment", "granted": True}]),
                          headers=REC)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    r = await client.post("/v1/patients", json=_body(phone="+911111111112", unknown="x"), headers=REC)
    assert r.status_code == 422
    r = await client.post("/v1/patients", json=_body(phone="+911111111113"), headers=auth("doctor"))
    assert r.status_code == 403
    r = await client.post("/v1/patients", json=_body(phone="+911111111114"))
    assert r.status_code == 401


async def test_own_record_scope_t2(client):
    a = await _register(client, first_name="Alpha", phone="+912222222201")
    b = await _register(client, first_name="Beta", phone="+912222222202")
    me = auth("patient", patient_id=a["id"])
    r = await client.get(f"/v1/patients/{a['id']}", headers=me)
    assert r.status_code == 200 and r.json()["phone"] == "+912222222201"
    r = await client.get(f"/v1/patients/{b['id']}", headers=me)
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    async with await _db(client) as s:
        rows = (await s.execute(select(AuditLog).where(AuditLog.resource_id == b["id"],
                                                       AuditLog.outcome == "denied"))).scalars().all()
        assert rows and rows[0].actor_role == "patient" and rows[0].patient_ref == patient_ref(b["id"])
    # patients may not search
    assert (await client.get("/v1/patients", headers=me)).status_code == 403
    # consents: own ok, other denied
    r = await client.get(f"/v1/patients/{a['id']}/consents", headers=me)
    assert r.status_code == 200
    assert {c["type"]: c["granted"] for c in r.json()["items"]} == {
        "treatment": True, "data_processing": True, "reminders": False}
    r = await client.post(f"/v1/patients/{a['id']}/consents", json={"type": "reminders", "granted": True},
                          headers=me)
    assert r.status_code == 201
    assert {c["type"]: c["granted"] for c in r.json()["items"]}["reminders"] is True
    assert (await client.get(f"/v1/patients/{b['id']}/consents", headers=me)).status_code == 403
    # patient may not change name
    r = await client.put(f"/v1/patients/{a['id']}", json={"first_name": "Gamma"}, headers=me)
    assert r.status_code == 403
    r = await client.put(f"/v1/patients/{b['id']}", json={"email": "x@example.test"}, headers=me)
    assert r.status_code == 403


async def test_minimal_view_by_role(client):
    p = await _register(client, first_name="Minna", phone="+913333333301")
    for role in ("lab_technician", "pharmacist"):
        r = await client.get(f"/v1/patients/{p['id']}", params={"view": "full"}, headers=auth(role))
        assert r.status_code == 200
        assert set(r.json()) == {"id", "mrn", "first_name", "last_name", "dob", "sex", "view"}
    r = await client.get(f"/v1/patients/{p['id']}", headers=auth("billing_officer"))
    assert r.json()["insurance_id"] == "INS-SYN-777" and "phone" not in r.json()
    r = await client.get(f"/v1/patients/{p['id']}", params={"view": "minimal"}, headers=auth("doctor"))
    assert "phone" not in r.json()
    r = await client.get(f"/v1/patients/{p['id']}", headers=auth("doctor"))
    assert r.json()["phone"] == "+913333333301"
    assert (await client.get(f"/v1/patients/{p['id']}", headers=auth("sre"))).status_code == 403
    assert (await client.get(f"/v1/patients/{uuid.uuid4()}", headers=auth("doctor"))).status_code == 404


async def test_search_paginated(client):
    for i in range(3):
        await _register(client, first_name="Searchy", last_name=f"Pagetest{i}", phone=f"+91444444440{i}")
    r = await client.get("/v1/patients", params={"query": "searchy", "page": 1, "page_size": 2, "dob": "",
                                                 "phone": ""}, headers=REC)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 3 and len(body["items"]) == 2 and body["page_size"] == 2
    r = await client.get("/v1/patients", params={"query": "searchy", "page": 2, "page_size": 2}, headers=REC)
    assert len(r.json()["items"]) == 1
    r = await client.get("/v1/patients", params={"phone": "04444444401", "dob": "1984-03-09"},
                         headers=auth("nurse"))
    assert r.json()["total"] == 1 and r.json()["items"][0]["last_name"] == "Pagetest1"
    r = await client.get("/v1/patients", params={"dob": "bad"}, headers=REC)
    assert r.status_code == 422
    assert (await client.get("/v1/patients", headers=auth("lab_technician"))).status_code == 403


async def test_contact_update_history_and_contact_endpoint(client):
    p = await _register(client, first_name="Contacta", phone="+915555555501")
    me = auth("patient", patient_id=p["id"])
    r = await client.put(f"/v1/patients/{p['id']}", json={"phone": "+915555555599", "reminder_channel": "email"},
                         headers=me)
    assert r.status_code == 200, r.text
    assert set(r.json()["changed_fields"]) == {"phone", "reminder_channel"}
    r = await client.get(f"/v1/patients/{p['id']}/contact-history", headers=REC)
    items = r.json()["items"]
    phone_row = [i for i in items if i["field"] == "phone"][0]
    assert phone_row["old_value_hash"] and "5555555501" not in phone_row["old_value_hash"]
    # contact endpoint: masked for receptionist, raw for system
    r = await client.get(f"/v1/patients/{p['id']}/contact", headers=REC)
    body = r.json()
    assert body["preferred_channel"] == "email" and body["masked"] is True
    assert body["phone"].endswith("599") and "5555555599" not in body["phone"]
    assert body["email"] != "zorblat.q@example.test"
    r = await client.get(f"/v1/patients/{p['id']}/contact", headers=auth("system", agent="concierge"))
    assert r.json()["phone"] == "+915555555599" and r.json()["email"] == "zorblat.q@example.test"
    assert (await client.get(f"/v1/patients/{p['id']}/contact", headers=auth("doctor"))).status_code == 403
    async with await _db(client) as s:
        row = (await s.execute(select(AuditLog).where(AuditLog.resource_type == "patient_contact",
                                                      AuditLog.actor_role == "system"))).scalars().first()
        assert row.ai_agent == "concierge" and row.purpose == "agent:concierge"
    # receptionist edits name -> duplicate of another record is rejected
    other = await _register(client, first_name="Dupla", phone="+915555555502")
    r = await client.put(f"/v1/patients/{p['id']}",
                         json={"first_name": "Dupla", "phone": "+915555555502"}, headers=REC)
    assert r.status_code == 409 and r.json()["error"]["details"][0]["patient_id"] == other["id"]


async def test_no_pii_in_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    name, last, phone, email = "Xylophonia", "Brumbleshanks", "+916666666601", "xylo.b@example.test"
    p = await _register(client, first_name=name, last_name=last, phone=phone, email=email)
    await client.post("/v1/patients", json=_body(first_name=name, last_name=last, phone=phone, email=email),
                      headers=REC)
    await client.get(f"/v1/patients/{p['id']}", headers=auth("doctor"))
    await client.get("/v1/patients", params={"query": name}, headers=REC)
    await client.put(f"/v1/patients/{p['id']}", json={"address": "1 Hidden Road"}, headers=REC)
    await client.get(f"/v1/patients/{p['id']}/contact", headers=auth("system", agent="concierge"))
    assert caplog.records
    fmt = JsonFormatter()
    text = "\n".join(fmt.format(r) for r in caplog.records) + caplog.text
    assert_no_pii(text, [name, last, phone, "6666666601", email, "1 Hidden Road", "INS-SYN-777"])
    assert patient_ref(p["id"]) in text


async def test_health(client):
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200
