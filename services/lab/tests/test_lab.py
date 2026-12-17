"""LAB-1 / AG-4 tests: flagging, results + critical alerts in one transaction (T4), ack, lateness, release
gating, PII (lab values never in logs)."""

import io
import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.db_models import CriticalAlert
from app.domain import Range, can_transition, flag_value, is_abnormal
from app.jobs import mark_late_alerts
from sh_common.logging import JsonFormatter
from sh_common.models import Outbox
from sh_common.outbox import build_envelope
from sh_common.testing import assert_no_pii, auth

DOC_ID = str(uuid.uuid4())
DOC = auth("doctor", staff_id=DOC_ID)
LAB = auth("lab_technician")
SYS = auth("system", agent="lab_results")
K = Range(3.5, 5.1, 2.5, 6.5)


@pytest.mark.parametrize(("value", "flag"), [
    (4.0, "normal"), (3.5, "normal"), (5.1, "normal"), (3.0, "low"), (5.5, "high"),
    (2.5, "critical_low"), (1.9, "critical_low"), (6.5, "critical_high"), (7.2, "critical_high"),
])
def test_flag_value(value, flag):
    assert flag_value(value, K) == flag


def test_flag_without_critical_bounds_and_helpers():
    r = Range(0.4, 4.0)
    assert flag_value(100.0, r) == "high" and flag_value(0.1, r) == "low"
    assert flag_value(5.0, Range(None, None)) == "normal"
    assert is_abnormal(["normal", "high"]) and not is_abnormal(["normal"])
    assert can_transition("ordered", "sample_collected") and not can_transition("resulted", "in_progress")


async def _order(client, patient_id: str, tests: list[str]) -> str:
    oid = str(uuid.uuid4())
    env = build_envelope("LabOrdered", {"order_id": oid, "encounter_id": str(uuid.uuid4()), "patient_id": patient_id,
                                        "ordering_doctor_id": DOC_ID, "tests": tests}, patient_id=patient_id)
    consumer = client.app.state.ctx.consumer
    assert await consumer.handle(env) == "processed"
    assert await consumer.handle(env) == "duplicate"
    return oid


async def _events(client, event_type: str, order_id: str) -> list[dict]:
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(Outbox).where(Outbox.event_type == event_type))).scalars().all()
        return [r.payload for r in rows if r.payload["data"]["order_id"] == order_id]


async def test_catalog_seeded_and_reference_range(client):
    r = await client.get("/v1/lab/reference-ranges/k", headers=SYS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["unit"] == "mmol/L" and body["critical_high"] == 6.5 and body["test_group"] == "biochemistry"
    assert (await client.get("/v1/lab/reference-ranges/NOPE", headers=LAB)).status_code == 404
    assert (await client.get("/v1/lab/reference-ranges/K", headers=auth("patient"))).status_code == 403


async def test_queue_status_and_results_normal(client):
    pid = str(uuid.uuid4())
    oid = await _order(client, pid, ["HB", "NA"])
    r = await client.get("/v1/lab/orders", params={"status": "ordered"}, headers=LAB)
    assert any(o["id"] == oid for o in r.json()["items"])
    r = await client.put(f"/v1/lab/orders/{oid}/status", json={"status": "sample_collected"}, headers=LAB)
    assert r.status_code == 200 and r.json()["status"] == "sample_collected"
    r = await client.put(f"/v1/lab/orders/{oid}/status", json={"status": "sample_collected"}, headers=LAB)
    assert r.status_code == 409
    r = await client.post(f"/v1/lab/orders/{oid}/results", json={"results": [{"test_code": "K", "value": 4}]},
                          headers=LAB)
    assert r.status_code == 422  # not part of the order
    r = await client.post(f"/v1/lab/orders/{oid}/results",
                          json={"results": [{"test_code": "HB", "value": 13.5}, {"test_code": "NA", "value": 140}]},
                          headers=LAB)
    assert r.status_code == 201, r.text
    assert r.json()["abnormal"] is False and r.json()["critical_alert_ids"] == []
    ev = await _events(client, "LabResultReady", oid)
    assert len(ev) == 1 and ev[0]["data"]["abnormal"] is False and ev[0]["data"]["test_codes"] == ["HB", "NA"]
    assert await _events(client, "CriticalLabValueDetected", oid) == []
    r = await client.post(f"/v1/lab/orders/{oid}/results", json={"results": [{"test_code": "HB", "value": 1}]},
                          headers=LAB)
    assert r.status_code == 409
    assert (await client.post(f"/v1/lab/orders/{oid}/results", json={"results": [{"test_code": "HB", "value": 1}]},
                              headers=DOC)).status_code == 403


async def test_critical_value_t4_ack_and_pii(client):
    pid = str(uuid.uuid4())
    oid = await _order(client, pid, ["K", "GLU"])
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        r = await client.post(f"/v1/lab/orders/{oid}/results",
                              json={"results": [{"test_code": "K", "value": 7.137}, {"test_code": "GLU", "value": 5.1}]},
                              headers=LAB)
        assert r.status_code == 201, r.text
    finally:
        root.removeHandler(handler)
    body = r.json()
    assert body["abnormal"] is True and len(body["critical_alert_ids"]) == 1
    assert {x["test_code"]: x["flag"] for x in body["results"]} == {"K": "critical_high", "GLU": "normal"}
    # T4: both events written to the outbox (same transaction as the result rows)
    ready = await _events(client, "LabResultReady", oid)
    crit = await _events(client, "CriticalLabValueDetected", oid)
    assert len(ready) == 1 and ready[0]["data"]["abnormal"] is True
    assert len(crit) == 1 and crit[0]["data"]["flag"] == "critical_high" and crit[0]["data"]["value"] == 7.137
    assert crit[0]["data"]["alert_id"] == body["critical_alert_ids"][0]
    assert crit[0]["data"]["ordering_doctor_id"] == DOC_ID
    # PII: the lab value never reaches logs
    logs = buf.getvalue()
    assert "lab.critical_alert.sent" in logs
    assert_no_pii(logs, ["7.137", pid])

    r = await client.get("/v1/lab/critical-alerts", params={"status": "sent"}, headers=DOC)
    alert = [a for a in r.json()["items"] if a["order_id"] == oid][0]
    assert alert["test_code"] == "K" and alert["doctor_id"] == DOC_ID
    assert (await client.post(f"/v1/lab/critical-alerts/{alert['id']}/acknowledge", headers=LAB)).status_code == 403
    r = await client.post(f"/v1/lab/critical-alerts/{alert['id']}/acknowledge", headers=DOC)
    assert r.status_code == 200 and r.json()["status"] == "acknowledged" and r.json()["ack_by"] == DOC_ID
    assert (await client.post(f"/v1/lab/critical-alerts/{alert['id']}/acknowledge", headers=DOC)).status_code == 409


async def test_lateness_checker_marks_late(client):
    pid = str(uuid.uuid4())
    oid = await _order(client, pid, ["TROP"])
    r = await client.post(f"/v1/lab/orders/{oid}/results", json={"results": [{"test_code": "TROP", "value": 250}]},
                          headers=LAB)
    alert_id = r.json()["critical_alert_ids"][0]
    sm = client.app.state.ctx.db.sessionmaker
    assert await mark_late_alerts(sm, 300) == 0  # fresh alert is not late at the default target
    async with sm() as s:
        a = await s.get(CriticalAlert, uuid.UUID(alert_id))
        assert a.status == "sent"
        await s.execute(update(CriticalAlert).where(CriticalAlert.id == a.id)
                        .values(sent_at=a.sent_at - timedelta(seconds=10)))
        await s.commit()
    assert await mark_late_alerts(sm, 5) >= 1
    async with sm() as s:
        assert (await s.get(CriticalAlert, uuid.UUID(alert_id))).status == "late"
    r = await client.get("/v1/lab/critical-alerts", params={"status": "late"}, headers=auth("admin"))
    assert any(a["id"] == alert_id for a in r.json()["items"])
    # a late alert can still be acknowledged
    r = await client.post(f"/v1/lab/critical-alerts/{alert_id}/acknowledge", headers=DOC)
    assert r.json()["status"] == "acknowledged"


async def test_explanation_release_gates_patient_visibility(client):
    pid = str(uuid.uuid4())
    oid = await _order(client, pid, ["HB"])
    patient = auth("patient", patient_id=pid)
    r = await client.post(f"/v1/lab/orders/{oid}/explanations", json={"text": "Too early"}, headers=SYS)
    assert r.status_code == 409  # no results yet
    await client.post(f"/v1/lab/orders/{oid}/results", json={"results": [{"test_code": "HB", "value": 10.2}]},
                      headers=LAB)
    assert (await client.get(f"/v1/lab/results/{oid}", headers=patient)).status_code == 404
    assert (await client.get("/v1/lab/results", params={"patient_id": pid}, headers=patient)).json()["items"] == []

    assert (await client.post(f"/v1/lab/orders/{oid}/explanations", json={"text": "x"}, headers=DOC)).status_code == 403
    r = await client.post(f"/v1/lab/orders/{oid}/explanations",
                          json={"text": "Your haemoglobin is slightly low."}, headers=SYS)
    assert r.status_code == 201 and r.json()["status"] == "draft"
    draft_id = r.json()["id"]
    assert (await client.get(f"/v1/lab/results/{oid}", headers=patient)).status_code == 404  # draft is not enough

    # staff see everything, including drafts; get_results tool reads by encounter
    staff = (await client.get(f"/v1/lab/results/{oid}", headers=SYS)).json()
    assert staff["results"][0]["flag"] == "low" and staff["explanations"][0]["status"] == "draft"
    enc = staff["encounter_id"]
    r = await client.get("/v1/lab/results", params={"encounter_id": enc}, headers=SYS)
    assert [x["order_id"] for x in r.json()["items"]] == [oid]

    r = await client.post(f"/v1/lab/explanations/{draft_id}/release", headers=DOC)
    assert r.status_code == 200 and r.json()["status"] == "released"
    assert (await client.post(f"/v1/lab/explanations/{draft_id}/reject", json={"reason": "no"},
                              headers=DOC)).status_code == 409
    r = await client.get(f"/v1/lab/results/{oid}", headers=patient)
    assert r.status_code == 200 and r.json()["explanation"]["text"].startswith("Your haemoglobin")
    assert "explanations" not in r.json()
    r = await client.get("/v1/lab/results", params={"patient_id": pid}, headers=patient)
    assert [x["order_id"] for x in r.json()["items"]] == [oid]
    other = auth("patient", patient_id=str(uuid.uuid4()))
    assert (await client.get(f"/v1/lab/results/{oid}", headers=other)).status_code == 403
    assert (await client.get("/v1/lab/results", params={"patient_id": pid}, headers=other)).status_code == 403

    # reject path
    r = await client.post(f"/v1/lab/orders/{oid}/explanations", json={"text": "second"}, headers=SYS)
    r = await client.post(f"/v1/lab/explanations/{r.json()['id']}/reject", json={"reason": "tone"}, headers=DOC)
    assert r.json()["status"] == "rejected"


async def test_rbac_health_and_routes(client):
    from app.api import router

    for route in router.routes:
        deps = [d.call for d in route.dependant.dependencies]
        assert any(hasattr(d, "__sh_roles__") or hasattr(d, "__sh_public__") for d in deps), route.path
    assert (await client.get("/v1/lab/orders")).status_code == 401
    assert (await client.get("/v1/lab/orders", headers=auth("patient"))).status_code == 403
    assert (await client.get("/v1/lab/results", headers=DOC)).status_code == 422
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200
