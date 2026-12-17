"""PHA-1 / AG-5 tests: queue intake, safety checks (T6), decisions, dispensing, reorder alerts (T17), RBAC."""

import uuid

from sqlalchemy import select

from app.domain import (
    check_allergy,
    crossed_reorder,
    dispense_quantity,
    drug_uuid,
    frequency_per_day,
    is_grounded,
)
from sh_common.models import Outbox
from sh_common.outbox import build_envelope
from sh_common.testing import auth

PHA = auth("pharmacist", staff_id="PHA-001")
SYS = auth("system", agent="pharmacy_safety")


# ---------------------------------------------------------------- unit
def test_frequency_and_quantity_unit():
    assert [frequency_per_day(f) for f in ("OD", "bd", "TDS", "QID", "3x/day", "weird")] == [1, 2, 3, 4, 3, 1]
    assert dispense_quantity(500, "mg", "TDS", 5, "500 mg", "mg") == 15
    assert dispense_quantity(1000, "mg", "BD", 3, "500 mg", "mg") == 12
    assert dispense_quantity(2, "tablet", "OD", 7, "5 mg", "mg") == 14
    assert dispense_quantity(500, "mg", "STAT", 5, "500 mg", "mg") == 1


def test_allergy_rule_unit_t6():
    items = [{"drug_id": "x", "drug_name": "Amoxicillin", "drug_class": "penicillins"},
             {"drug_id": "y", "drug_name": "Paracetamol", "drug_class": "analgesics"}]
    w = check_allergy(items, [{"substance": "penicillin", "substance_class": "Penicillins"}])
    assert len(w) == 1 and w[0]["severity"] == "high" and w[0]["type"] == "allergy"
    assert w[0]["source"]["doc_id"] == "rule:allergy-class" and is_grounded(w[0])
    assert check_allergy(items, []) == []


def test_crossed_reorder_unit():
    assert crossed_reorder(60, 46, 50) is True
    assert crossed_reorder(46, 30, 50) is False
    assert crossed_reorder(60, 51, 50) is False
    assert crossed_reorder(51, 50, 50) is True


# ---------------------------------------------------------------- helpers
async def _issue(client, items, prescription_id=None, patient_id=None):
    pid = prescription_id or str(uuid.uuid4())
    env = build_envelope("PrescriptionIssued", {
        "prescription_id": pid, "encounter_id": str(uuid.uuid4()), "patient_id": patient_id or str(uuid.uuid4()),
        "prescriber_id": "DOC-001", "items": items})
    assert await client.app.state.ctx.consumer.handle(env) == "processed"
    return pid, env


async def _outbox(client, event_type):
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(Outbox).where(Outbox.event_type == event_type))).scalars().all()
    return [r.payload for r in rows]


# ---------------------------------------------------------------- integration
async def test_catalogue_seeded(client):
    r = await client.get("/v1/drugs", params={"query": "amox"}, headers=auth("doctor"))
    assert r.status_code == 200 and r.json()["total"] >= 2
    r = await client.get(f"/v1/drugs/{drug_uuid('AMOX500')}", headers=auth("nurse"))
    assert r.status_code == 200 and r.json()["drug_class"] == "penicillins" and r.json()["stock_quantity"] > 0
    r = await client.get("/v1/drugs/AMOX500", headers=SYS)
    assert r.status_code == 200
    r = await client.get("/v1/stock", params={"drug_id": "AMOX500"}, headers=auth("admin"))
    assert r.status_code == 200 and len(r.json()["items"]) == 1


async def test_duplicate_prescription_event_no_double_queue(client):
    items = [{"drug_id": str(drug_uuid("PARA500")), "dose": 500, "unit": "mg", "frequency": "QID", "days": 3}]
    pid, env = await _issue(client, items)
    consumer = client.app.state.ctx.consumer
    assert await consumer.handle(env) == "duplicate"
    # same prescription re-published under a different event id
    env2 = build_envelope("PrescriptionIssued", env["data"])
    assert await consumer.handle(env2) == "processed"
    r = await client.get("/v1/pharmacy/queue", params={"status": "pending_check", "page_size": 100}, headers=PHA)
    assert [q["prescription_id"] for q in r.json()["items"]].count(pid) == 1


async def test_t6_allergy_conflict_warning_with_source(client):
    items = [{"drug_id": str(drug_uuid("AMOX500")), "dose": 500, "unit": "mg", "frequency": "TDS", "days": 5}]
    pid, _ = await _issue(client, items)
    body = {"allergies": [{"substance": "penicillin", "substance_class": "penicillins"}],
            "warnings": [
                {"type": "interaction", "severity": "medium", "message": "Grounded interaction note",
                 "source": {"doc_id": "kb-interactions-12", "title": "Interaction reference", "chunk": "..."}},
                {"type": "interaction", "severity": "low", "message": "Ungrounded claim"}]}
    r = await client.post(f"/v1/pharmacy/queue/{pid}/safety-checks", json=body, headers=SYS)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["status"] == "awaiting_pharmacist" and out["dropped_ungrounded"] == 1
    allergy = [w for w in out["warnings"] if w["type"] == "allergy"]
    assert len(allergy) == 1 and allergy[0]["severity"] == "high"
    assert allergy[0]["source"]["doc_id"] == "rule:allergy-class"
    assert all(w.get("source", {}).get("doc_id") for w in out["warnings"])
    # pharmacist sees the warnings
    r = await client.get(f"/v1/pharmacy/queue/{pid}", headers=PHA)
    assert r.status_code == 200
    assert any(w["type"] == "allergy" for w in r.json()["warnings"])
    assert r.json()["items"][0]["drug_class"] == "penicillins"


async def test_override_requires_reason_and_dispense_requires_decision(client):
    items = [{"drug_id": str(drug_uuid("IBUP400")), "dose": 400, "unit": "mg", "frequency": "TDS", "days": 2}]
    pid, _ = await _issue(client, items)
    r = await client.post("/v1/dispense", json={"prescription_id": pid}, headers=PHA)
    assert r.status_code == 409
    r = await client.post(f"/v1/pharmacy/queue/{pid}/decision", json={"decision": "override"}, headers=PHA)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    r = await client.post(f"/v1/pharmacy/queue/{pid}/decision", json={"decision": "reject", "reason": "  "},
                          headers=PHA)
    assert r.status_code == 422
    r = await client.post(f"/v1/pharmacy/queue/{pid}/decision", json={"decision": "reject",
                                                                      "reason": "Duplicate therapy"}, headers=PHA)
    assert r.status_code == 201 and r.json()["status"] == "rejected"
    r = await client.post("/v1/dispense", json={"prescription_id": pid}, headers=PHA)
    assert r.status_code == 409


async def test_dispense_decrements_stock_and_emits(client):
    drug = str(drug_uuid("AZIT500"))
    before = (await client.get(f"/v1/drugs/{drug}", headers=PHA)).json()["stock_quantity"]
    patient = str(uuid.uuid4())
    items = [{"drug_id": drug, "dose": 500, "unit": "mg", "frequency": "OD", "days": 3}]
    pid, _ = await _issue(client, items, patient_id=patient)
    r = await client.post(f"/v1/pharmacy/queue/{pid}/decision", json={"decision": "approve"}, headers=PHA)
    assert r.status_code == 201
    r = await client.post("/v1/dispense", json={"prescription_id": pid}, headers=PHA)
    assert r.status_code == 201, r.text
    assert r.json()["items"] == [{"drug_id": drug, "qty": 3}]
    after = (await client.get(f"/v1/drugs/{drug}", headers=PHA)).json()["stock_quantity"]
    assert after == before - 3
    evs = [e for e in await _outbox(client, "MedicationDispensed") if e["data"]["prescription_id"] == pid]
    assert len(evs) == 1 and evs[0]["data"]["patient_id"] == patient
    assert evs[0]["data"]["items"] == [{"drug_id": drug, "qty": 3}]
    assert evs[0]["patient_ref"] and patient not in str(evs[0]["patient_ref"])
    r = await client.post("/v1/dispense", json={"prescription_id": pid}, headers=PHA)
    assert r.status_code == 409


async def test_t17_reorder_alert_exactly_once(client):
    drug = str(drug_uuid("WARF5"))  # seeded: stock 60, reorder level 50
    for _ in range(2):  # 60 -> 46 (crosses) -> 32 (already below: no second alert)
        items = [{"drug_id": drug, "dose": 5, "unit": "mg", "frequency": "OD", "days": 14}]
        pid, _ = await _issue(client, items)
        await client.post(f"/v1/pharmacy/queue/{pid}/decision",
                          json={"decision": "override", "reason": "Reviewed INR"}, headers=PHA)
        r = await client.post("/v1/dispense", json={"prescription_id": pid}, headers=PHA)
        assert r.status_code == 201, r.text
    alerts = [e for e in await _outbox(client, "StockBelowReorderLevel") if e["data"]["drug_id"] == drug]
    assert len(alerts) == 1
    assert alerts[0]["data"] == {"drug_id": drug, "category": "anticoagulant", "level": 46, "reorder_level": 50}
    r = await client.get("/v1/stock", params={"below_reorder": "true"}, headers=auth("nurse"))
    assert drug in [i["drug_id"] for i in r.json()["items"]]


async def test_stock_insufficient_409(client):
    drug = str(drug_uuid("SALB100"))  # seeded stock 50
    items = [{"drug_id": drug, "dose": 1, "unit": "puff", "frequency": "QID", "days": 30}]
    pid, _ = await _issue(client, items)
    await client.post(f"/v1/pharmacy/queue/{pid}/decision", json={"decision": "approve"}, headers=PHA)
    r = await client.post("/v1/dispense", json={"prescription_id": pid}, headers=PHA)
    assert r.status_code == 409 and r.json()["error"]["code"] == "STOCK_INSUFFICIENT"
    assert (await client.get(f"/v1/drugs/{drug}", headers=PHA)).json()["stock_quantity"] == 50


async def test_rbac(client):
    r = await client.get("/v1/pharmacy/queue", headers=auth("doctor"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    r = await client.post("/v1/dispense", json={"prescription_id": str(uuid.uuid4())}, headers=SYS)
    assert r.status_code == 403
    r = await client.get("/v1/stock", headers=auth("patient"))
    assert r.status_code == 403
    r = await client.get("/v1/drugs")
    assert r.status_code == 401
    r = await client.get(f"/v1/pharmacy/queue/{uuid.uuid4()}", headers=PHA)
    assert r.status_code == 404


async def test_health(client):
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200
