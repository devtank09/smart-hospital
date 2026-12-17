"""EMR-1/EMR-2 tests: event handlers, notes amendment history (T16), orders, prescriptions, summaries, RBAC."""

import uuid

from sqlalchemy import select

from app.domain import consultation_services, encounter_type_for_checkin
from sh_common.models import AuditLog, Outbox
from sh_common.outbox import build_envelope
from sh_common.testing import auth

DOC_ID = str(uuid.uuid4())
DOC = auth("doctor", staff_id=DOC_ID)
NURSE = auth("nurse")


def test_domain_unit():
    assert encounter_type_for_checkin("walk_in") == "walk_in"
    assert encounter_type_for_checkin("scheduled") == "opd"
    assert consultation_services("derm") == ["CONSULT-DERM"]
    assert consultation_services(None) == ["CONSULT-GEN"]


async def _outbox(client, event_type: str) -> list[dict]:
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(Outbox).where(Outbox.event_type == event_type))).scalars().all()
        return [r.payload for r in rows]


async def _checkin(client, patient_id: str, dept: str = "CARD") -> str:
    appt = str(uuid.uuid4())
    env = build_envelope("PatientCheckedIn", {
        "appointment_id": appt, "patient_id": patient_id, "doctor_id": DOC_ID, "department_code": dept,
        "checked_in_at": "2026-12-17T09:00:00Z", "type": "scheduled"}, patient_id=patient_id)
    consumer = client.app.state.ctx.consumer
    assert await consumer.handle(env) == "processed"
    assert await consumer.handle(env) == "duplicate"
    r = await client.get(f"/v1/patients/{patient_id}/encounters", headers=DOC)
    assert r.status_code == 200
    items = [e for e in r.json()["items"] if e["appointment_id"] == appt]
    assert len(items) == 1
    return items[0]["id"]


async def test_checkin_opens_encounter_idempotent(client):
    pid = str(uuid.uuid4())
    consumer = client.app.state.ctx.consumer
    assert await consumer.handle(build_envelope("PatientRegistered", {"patient_id": pid, "mrn": "MRN-000777"})) \
        == "processed"
    eid = await _checkin(client, pid)
    r = await client.get(f"/v1/encounters/{eid}", headers=DOC)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["type"] == "opd" and body["status"] == "open"
    assert body["doctor_id"] == DOC_ID and body["department_code"] == "CARD"
    assert list(body)[:1] == ["id"] and "allergies" in body
    # a re-delivered event with a new event id for the same appointment must not open a second encounter
    env = build_envelope("PatientCheckedIn", {
        "appointment_id": body["appointment_id"], "patient_id": pid, "doctor_id": DOC_ID,
        "department_code": "CARD", "checked_in_at": "2026-12-17T09:00:00Z", "type": "scheduled"})
    assert await consumer.handle(env) == "processed"
    r = await client.get(f"/v1/patients/{pid}/encounters", headers=DOC)
    assert len(r.json()["items"]) == 1


async def test_note_amendment_keeps_history_t16(client):
    pid = str(uuid.uuid4())
    eid = await _checkin(client, pid)
    r = await client.post(f"/v1/encounters/{eid}/notes", json={"kind": "complaint", "text": "Chest pain 2 days"},
                          headers=DOC)
    assert r.status_code == 201, r.text
    nid = r.json()["id"]
    r = await client.put(f"/v1/notes/{nid}", json={"text": "Chest pain 3 days"}, headers=DOC)
    assert r.status_code == 422  # amend_reason required
    r = await client.put(f"/v1/notes/{nid}", json={"text": "Chest pain 3 days", "amend_reason": "typo in duration"},
                         headers=DOC)
    assert r.status_code == 200, r.text
    note = r.json()
    assert note["current_version"] == 2 and note["text"] == "Chest pain 3 days"
    assert [v["text"] for v in note["versions"]] == ["Chest pain 2 days", "Chest pain 3 days"]
    assert note["versions"][1]["amend_reason"] == "typo in duration"
    enc = (await client.get(f"/v1/encounters/{eid}", headers=DOC)).json()
    assert len(enc["notes"][0]["versions"]) == 2
    r = await client.post(f"/v1/encounters/{eid}/notes", json={"kind": "plan", "text": "x"}, headers=NURSE)
    assert r.status_code == 403


async def test_orders_prescriptions_close_and_events(client):
    pid = str(uuid.uuid4())
    eid = await _checkin(client, pid, dept="derm")
    r = await client.post(f"/v1/encounters/{eid}/orders", json={"tests": ["hb", "K"]}, headers=DOC)
    assert r.status_code == 201, r.text
    order_id = r.json()["id"]
    lab_events = [e for e in await _outbox(client, "LabOrdered") if e["data"]["order_id"] == order_id]
    assert len(lab_events) == 1
    assert lab_events[0]["data"]["tests"] == ["HB", "K"] and lab_events[0]["data"]["ordering_doctor_id"] == DOC_ID
    assert lab_events[0]["patient_ref"] and pid not in str({k: v for k, v in lab_events[0].items() if k != "data"})

    # LabResultReady links the result reference
    env = build_envelope("LabResultReady", {"order_id": order_id, "patient_id": pid, "ordering_doctor_id": DOC_ID,
                                            "result_ref": f"lab:{order_id}", "abnormal": True,
                                            "test_codes": ["HB", "K"]})
    assert await client.app.state.ctx.consumer.handle(env) == "processed"
    r = await client.get(f"/v1/encounters/{eid}/orders", headers=auth("system", agent="clinical_docs"))
    o = r.json()["items"][0]
    assert o["status"] == "resulted" and o["result_ref"] == f"lab:{order_id}"

    item = {"drug_id": "DRG-AMOX-500", "dose": 500, "unit": "mg", "frequency": "TID", "days": 5}
    r = await client.post("/v1/prescriptions", json={"encounter_id": eid, "items": [item]}, headers=DOC)
    assert r.status_code == 201, r.text
    rx_id = r.json()["id"]
    ev = [e for e in await _outbox(client, "PrescriptionIssued") if e["data"]["prescription_id"] == rx_id]
    assert len(ev) == 1 and ev[0]["data"]["items"][0]["route"] == "oral"
    r = await client.get(f"/v1/prescriptions/{rx_id}", headers=auth("pharmacist"))
    assert r.status_code == 200 and r.json()["items"][0]["drug_id"] == "DRG-AMOX-500"

    env = build_envelope("MedicationDispensed", {"dispense_id": str(uuid.uuid4()), "prescription_id": rx_id,
                                                 "patient_id": pid, "items": [{"drug_id": "DRG-AMOX-500", "qty": 15}]})
    assert await client.app.state.ctx.consumer.handle(env) == "processed"
    enc = (await client.get(f"/v1/encounters/{eid}", headers=DOC)).json()
    assert enc["prescriptions"][0]["status"] == "dispensed" and enc["prescriptions"][0]["items"]

    r = await client.post(f"/v1/encounters/{eid}/diagnoses", json={"code": "j06.9", "description": "URTI"},
                          headers=DOC)
    assert r.status_code == 201
    r = await client.post(f"/v1/encounters/{eid}/close", headers=DOC)
    assert r.status_code == 200 and r.json()["status"] == "closed"
    closed = [e for e in await _outbox(client, "EncounterClosed") if e["data"]["encounter_id"] == eid]
    assert closed[0]["data"]["services"] == ["CONSULT-DERM"]
    assert (await client.post(f"/v1/encounters/{eid}/close", headers=DOC)).status_code == 409


async def test_summary_draft_approve_and_patient_view(client):
    pid = str(uuid.uuid4())
    eid = await _checkin(client, pid)
    await client.post(f"/v1/encounters/{eid}/notes", json={"kind": "findings", "text": "Secret finding"},
                      headers=DOC)
    await client.post(f"/v1/encounters/{eid}/diagnoses", json={"code": "I10", "description": "Hypertension"},
                      headers=DOC)
    body = {"kind": "encounter", "statements": [{"text": "BP elevated", "source_ref": "vitals:1"}]}
    r = await client.post(f"/v1/encounters/{eid}/summaries", json=body, headers=DOC)
    assert r.status_code == 403  # agents only create drafts
    r = await client.post(f"/v1/encounters/{eid}/summaries", json=body, headers=auth("system", agent="clinical_docs"))
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert r.json()["status"] == "draft" and r.json()["ai_generated"] is True

    patient = auth("patient", patient_id=pid)
    view = (await client.get(f"/v1/encounters/{eid}", headers=patient)).json()
    assert view["summaries"] == [] and "notes" not in view  # drafts never visible to patients

    edited = {"statements": [{"text": "BP elevated; start lifestyle advice", "source_ref": "vitals:1"}]}
    r = await client.post(f"/v1/summaries/{sid}/approve", json={"content": edited}, headers=DOC)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert r.json()["content"] == edited and r.json()["approved_by"] == DOC_ID
    assert (await client.post(f"/v1/summaries/{sid}/reject", json={"reason": "late"}, headers=DOC)).status_code == 409

    r = await client.get(f"/v1/encounters/{eid}", headers=patient)
    assert r.status_code == 200
    view = r.json()
    assert view["view"] == "summary" and "notes" not in view and "vitals" not in view
    assert view["summaries"][0]["content"] == edited and view["diagnoses"][0]["code"] == "I10"
    assert "Secret finding" not in r.text

    other = auth("patient", patient_id=str(uuid.uuid4()))
    assert (await client.get(f"/v1/encounters/{eid}", headers=other)).status_code == 403
    assert (await client.get(f"/v1/patients/{pid}/encounters", headers=other)).status_code == 403

    # reject path
    r = await client.post(f"/v1/encounters/{eid}/summaries", json=body, headers=auth("system", agent="clinical_docs"))
    r = await client.post(f"/v1/summaries/{r.json()['id']}/reject", json={"reason": "inaccurate"}, headers=DOC)
    assert r.json()["status"] == "rejected"


async def test_pharmacist_allergies_but_not_notes(client):
    pid = str(uuid.uuid4())
    eid = await _checkin(client, pid)
    r = await client.post(f"/v1/patients/{pid}/allergies",
                          json={"substance": "Amoxicillin", "substance_class": "penicillins", "reaction": "rash",
                                "severity": "severe"}, headers=NURSE)
    assert r.status_code == 201, r.text
    pha = auth("pharmacist")
    r = await client.get(f"/v1/patients/{pid}/allergies", headers=pha)
    assert r.status_code == 200 and r.json()["items"][0]["substance_class"] == "penicillins"
    assert (await client.get(f"/v1/encounters/{eid}", headers=pha)).status_code == 403
    assert (await client.get(f"/v1/patients/{pid}/vitals", headers=pha)).status_code == 403
    assert (await client.get(f"/v1/patients/{pid}/allergies", headers=auth("receptionist"))).status_code == 403
    enc = (await client.get(f"/v1/encounters/{eid}", headers=DOC)).json()
    assert enc["allergies"][0]["substance"] == "Amoxicillin"
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(AuditLog).where(AuditLog.resource_type == "allergy"))).scalars().all()
        assert any(a.actor_role == "pharmacist" and a.action == "read" for a in rows)
        assert all(a.patient_ref and a.patient_ref.startswith("p_") for a in rows)


async def test_vitals_triage_and_ipd(client):
    pid = str(uuid.uuid4())
    eid = await _checkin(client, pid)
    r = await client.post(f"/v1/encounters/{eid}/vitals", json={"bp_sys": 150, "bp_dia": 95, "pulse": 88},
                          headers=NURSE)
    assert r.status_code == 201, r.text
    assert (await client.post(f"/v1/encounters/{eid}/vitals", json={}, headers=NURSE)).status_code == 422
    r = await client.get(f"/v1/encounters/{eid}/vitals", headers=auth("system", agent="triage"))
    assert r.json()["items"][0]["bp_sys"] == 150
    r = await client.post(f"/v1/encounters/{eid}/triage-notes",
                          json={"urgency": "urgent", "department_code": "card", "reasons": ["chest pain"],
                                "red_flags": []}, headers=auth("system", agent="triage"))
    assert r.status_code == 201 and r.json()["ai_generated"] is True
    r = await client.post(f"/v1/encounters/{eid}/triage-notes", json={"urgency": "standard"}, headers=NURSE)
    assert r.json()["ai_generated"] is False

    adm = str(uuid.uuid4())
    consumer = client.app.state.ctx.consumer
    await consumer.handle(build_envelope("PatientAdmitted", {
        "admission_id": adm, "patient_id": pid, "bed_id": "B1", "ward_code": "GW1", "ward_type": "general",
        "admitted_at": "2026-12-17T10:00:00Z"}))
    encs = (await client.get(f"/v1/patients/{pid}/encounters", headers=DOC)).json()["items"]
    ipd = [e for e in encs if e["admission_id"] == adm][0]
    assert ipd["type"] == "ipd" and ipd["status"] == "open"
    await consumer.handle(build_envelope("PatientDischarged", {
        "admission_id": adm, "patient_id": pid, "bed_id": "B1", "discharged_at": "2026-12-19T10:00:00Z",
        "bed_days": 2, "ward_type": "general"}))
    ipd = (await client.get(f"/v1/encounters/{ipd['id']}", headers=DOC)).json()
    assert ipd["status"] == "closed" and ipd["closed_at"]

    adm2 = str(uuid.uuid4())
    await consumer.handle(build_envelope("PatientAdmitted", {
        "admission_id": adm2, "patient_id": pid, "bed_id": "B2", "ward_code": "GW1", "ward_type": "general",
        "admitted_at": "2026-12-20T10:00:00Z"}))
    await consumer.handle(build_envelope("AdmissionCancelled", {"admission_id": adm2, "patient_id": pid,
                                                                "reason_code": "entered_in_error"}))
    encs = (await client.get(f"/v1/patients/{pid}/encounters", headers=DOC)).json()["items"]
    assert [e for e in encs if e["admission_id"] == adm2][0]["status"] == "entered_in_error"


async def test_rbac_and_health(client):
    assert (await client.get(f"/v1/encounters/{uuid.uuid4()}")).status_code == 401
    assert (await client.get(f"/v1/encounters/{uuid.uuid4()}", headers=DOC)).status_code == 404
    r = await client.post("/v1/prescriptions", json={"encounter_id": str(uuid.uuid4()), "items": []}, headers=NURSE)
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200


def test_every_route_declares_roles():
    from app.api import router

    for route in router.routes:
        deps = [d.call for d in route.dependant.dependencies]
        assert any(hasattr(d, "__sh_roles__") or hasattr(d, "__sh_public__") for d in deps), route.path
