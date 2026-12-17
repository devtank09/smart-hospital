"""BIL-1 / BIL-2 tests: admission→discharge→invoice saga (T18), compensation, idempotency, pre-check (T7),
payments, patient scope."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select

from app.domain import compute_totals, drug_tariff_code, drug_uuid, invoice_number, precheck
from sh_common.models import Outbox
from sh_common.outbox import build_envelope
from sh_common.testing import auth

BIL = auth("billing_officer")


# ---------------------------------------------------------------- unit
def test_totals_and_numbering_unit():
    t = compute_totals([Decimal("10.10"), Decimal("20.20")], Decimal("0"))
    assert (t.subtotal, t.tax, t.total) == (Decimal("30.30"), Decimal("0.00"), Decimal("30.30"))
    t = compute_totals([Decimal("100")], Decimal("0.05"))
    assert t.total == t.subtotal + t.tax == Decimal("105.00")
    assert invoice_number(2026, 123) == "INV-2026-000123"
    assert drug_tariff_code(str(drug_uuid("AMOX500"))) == "DRUG-AMOX500"
    assert drug_tariff_code(str(uuid.uuid4())) == "DRUG-DEFAULT"


def test_precheck_rules_unit_t7():
    lines = [{"description": "Bed", "claim_code": "CC-BED-ICU", "tariff_code": "BED-ICU-DAY"},
             {"description": "Other drug", "claim_code": None, "tariff_code": "DRUG-DEFAULT"}]
    codes = {f["code"] for f in precheck("ipd", Decimal("250000"), lines, [], None, Decimal("200000"))}
    assert codes == {"MISSING_DISCHARGE_SUMMARY", "MISSING_DIAGNOSIS_CODE", "MISSING_INSURANCE_ID",
                     "LINE_WITHOUT_CLAIM_CODE", "AMOUNT_OVER_POLICY_CAP"}
    assert precheck("ipd", Decimal("100"), lines[:1], ["discharge_summary", "diagnosis_code"], "INS-1",
                    Decimal("200000")) == []


# ---------------------------------------------------------------- helpers
async def _emit(client, event_type, data, patient_id=None):
    env = build_envelope(event_type, data, patient_id=patient_id)
    assert await client.app.state.ctx.consumer.handle(env) == "processed"
    return env


async def _outbox(client, event_type):
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(Outbox).where(Outbox.event_type == event_type))).scalars().all()
    return [r.payload for r in rows]


def _now():
    return datetime.now(UTC).isoformat()


async def _accounts(client, patient):
    r = await client.get("/v1/accounts", params={"patient_id": patient}, headers=BIL)
    assert r.status_code == 200
    return r.json()["items"]


# ---------------------------------------------------------------- saga
async def test_t18_admission_discharge_invoice_saga(client):
    patient, adm = str(uuid.uuid4()), str(uuid.uuid4())
    consumer = client.app.state.ctx.consumer
    await _emit(client, "PatientRegistered", {"patient_id": patient, "mrn": "MRN-T18"}, patient)
    admitted = await _emit(client, "PatientAdmitted", {
        "admission_id": adm, "patient_id": patient, "bed_id": "ICU-01", "ward_code": "ICU-A", "ward_type": "icu",
        "admitted_at": _now()}, patient)
    dispensed = await _emit(client, "MedicationDispensed", {
        "dispense_id": str(uuid.uuid4()), "prescription_id": str(uuid.uuid4()), "patient_id": patient,
        "items": [{"drug_id": str(drug_uuid("AMOX500")), "qty": 15}, {"drug_id": str(uuid.uuid4()), "qty": 2}]},
        patient)
    # duplicates are idempotent
    assert await consumer.handle(admitted) == "duplicate"
    assert await consumer.handle(dispensed) == "duplicate"
    ipd = [a for a in await _accounts(client, patient) if a["type"] == "ipd"][0]
    r = await client.get(f"/v1/accounts/{ipd['id']}/charges", headers=auth("system", agent="billing"))
    assert r.status_code == 200 and len(r.json()["items"]) == 2  # drug charges land on the open IPD account

    discharged = await _emit(client, "PatientDischarged", {
        "admission_id": adm, "patient_id": patient, "bed_id": "ICU-01", "discharged_at": _now(), "bed_days": 3,
        "ward_type": "icu"}, patient)
    assert await consumer.handle(discharged) == "duplicate"

    r = await client.get("/v1/invoices", params={"patient_id": patient}, headers=BIL)
    invs = r.json()["items"]
    assert len(invs) == 1 and invs[0]["type"] == "ipd" and invs[0]["number"].startswith("INV-")
    r = await client.get(f"/v1/invoices/{invs[0]['id']}", headers=BIL)
    inv = r.json()
    codes = {ln["tariff_code"]: ln for ln in inv["lines"]}
    assert set(codes) == {"BED-ICU-DAY", "DRUG-AMOX500", "DRUG-DEFAULT"}
    assert codes["BED-ICU-DAY"]["qty"] == 3 and Decimal(codes["BED-ICU-DAY"]["amount"]) == Decimal("36000.00")
    assert Decimal(codes["DRUG-AMOX500"]["amount"]) == Decimal("180.00")
    # T18 reconciliation
    assert sum(Decimal(ln["amount"]) for ln in inv["lines"]) == Decimal(inv["subtotal"])
    assert Decimal(inv["total"]) == Decimal(inv["subtotal"]) + Decimal(inv["tax"])
    charges = (await client.get(f"/v1/accounts/{ipd['id']}/charges", headers=BIL)).json()["items"]
    assert sorted(c["id"] for c in charges) == sorted(ln["charge_id"] for ln in inv["lines"])
    assert all(c["status"] == "invoiced" for c in charges)
    # account closed; a second invoice attempt is rejected
    r = await client.post("/v1/invoices", json={"account_id": ipd["id"]}, headers=BIL)
    assert r.status_code == 409
    evs = [e for e in await _outbox(client, "InvoiceGenerated") if e["data"]["invoice_id"] == inv["id"]]
    assert len(evs) == 1 and evs[0]["data"]["type"] == "ipd"
    assert evs[0]["data"]["amount"] == float(Decimal(inv["total"]))
    assert inv["pdf_available"] is True
    r = await client.get(f"/v1/invoices/{inv['id']}/pdf", headers=BIL)
    assert r.status_code == 200
    raw = await client.get(r.json()["url"], headers=BIL)
    assert raw.status_code == 200 and raw.content.startswith(b"%PDF")

    # T7: discharge without documents → pre-check lists the missing items
    r = await client.post("/v1/claims/precheck", json={"invoice_id": inv["id"]},
                          headers=auth("system", agent="billing"))
    assert r.status_code == 200, r.text
    missing = {f["missing_item"] for f in r.json()["findings"] if f.get("missing_item")}
    assert {"discharge_summary", "diagnosis_code", "insurance_id"} <= missing
    assert "LINE_WITHOUT_CLAIM_CODE" in {f["code"] for f in r.json()["findings"]}  # DRUG-DEFAULT line
    claim_id = r.json()["claim_id"]
    r = await client.post(f"/v1/claims/{claim_id}/submit", headers=BIL)
    assert r.status_code == 409


async def test_admission_cancelled_voids(client):
    patient, adm = str(uuid.uuid4()), str(uuid.uuid4())
    await _emit(client, "PatientAdmitted", {
        "admission_id": adm, "patient_id": patient, "bed_id": "G-01", "ward_code": "GEN-A",
        "ward_type": "general", "admitted_at": _now()}, patient)
    await _emit(client, "LabResultReady", {
        "order_id": str(uuid.uuid4()), "patient_id": patient, "ordering_doctor_id": "DOC-1",
        "result_ref": "r-1", "abnormal": False, "test_codes": ["HB", "K"]}, patient)
    await _emit(client, "AdmissionCancelled", {"admission_id": adm, "patient_id": patient,
                                               "reason_code": "entered_in_error"}, patient)
    ipd = [a for a in await _accounts(client, patient) if a["type"] == "ipd"][0]
    assert ipd["status"] == "void"
    charges = (await client.get(f"/v1/accounts/{ipd['id']}/charges", headers=BIL)).json()["items"]
    assert len(charges) == 2 and all(c["status"] == "void" for c in charges)
    # a late discharge for the cancelled admission produces no invoice
    await _emit(client, "PatientDischarged", {
        "admission_id": adm, "patient_id": patient, "bed_id": "G-01", "discharged_at": _now(), "bed_days": 1,
        "ward_type": "general"}, patient)
    r = await client.get("/v1/invoices", params={"patient_id": patient}, headers=BIL)
    assert r.json()["total"] == 0
    r = await client.post("/v1/invoices", json={"account_id": ipd["id"]}, headers=BIL)
    assert r.status_code == 409


async def test_opd_invoice_payment_flow_and_patient_scope(client):
    patient = str(uuid.uuid4())
    await _emit(client, "PatientRegistered", {"patient_id": patient, "mrn": "MRN-OPD"}, patient)
    closed = await _emit(client, "EncounterClosed", {
        "encounter_id": str(uuid.uuid4()), "patient_id": patient, "doctor_id": "DOC-1", "department_code": "DERM",
        "services": ["CONSULT-DERM"]}, patient)
    # same encounter re-published under a new event id with the same charge → still a distinct event; but
    # replaying the same event is a no-op
    assert await client.app.state.ctx.consumer.handle(closed) == "duplicate"
    await _emit(client, "LabResultReady", {
        "order_id": str(uuid.uuid4()), "patient_id": patient, "ordering_doctor_id": "DOC-1", "result_ref": "r-2",
        "abnormal": True, "test_codes": ["GLU"]}, patient)
    accs = await _accounts(client, patient)
    assert len(accs) == 1 and accs[0]["type"] == "opd"
    r = await client.post("/v1/invoices", json={"account_id": accs[0]["id"]}, headers=BIL)
    assert r.status_code == 201, r.text
    inv = r.json()
    assert Decimal(inv["total"]) == Decimal("900.00") and len(inv["lines"]) == 2
    # no charges left → 422
    r = await client.post("/v1/invoices", json={"account_id": accs[0]["id"]}, headers=BIL)
    assert r.status_code == 422

    own = auth("patient", patient_id=patient)
    other = auth("patient", patient_id=str(uuid.uuid4()))
    assert (await client.get(f"/v1/invoices/{inv['id']}", headers=own)).status_code == 200
    r = await client.get(f"/v1/invoices/{inv['id']}", headers=other)
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    r = await client.get("/v1/invoices", headers=own)
    assert [i["id"] for i in r.json()["items"]] == [inv["id"]]
    assert (await client.get("/v1/invoices", params={"patient_id": patient}, headers=other)).status_code == 403
    assert (await client.post("/v1/payments", json={"invoice_id": inv["id"], "amount": "10", "method": "cash"},
                              headers=own)).status_code == 403

    r = await client.post("/v1/payments", json={"invoice_id": inv["id"], "amount": "400.00", "method": "card"},
                          headers=BIL)
    assert r.status_code == 201 and r.json()["invoice_status"] == "partially_paid"
    r = await client.post("/v1/payments", json={"invoice_id": inv["id"], "amount": "600.00", "method": "cash"},
                          headers=BIL)
    assert r.status_code == 422
    r = await client.post("/v1/payments", json={"invoice_id": inv["id"], "amount": "500.00", "method": "cash"},
                          headers=BIL)
    assert r.status_code == 201 and r.json()["invoice_status"] == "paid"
    pays = [e for e in await _outbox(client, "PaymentReceived") if e["data"]["invoice_id"] == inv["id"]]
    assert len(pays) == 2

    # complete documents → claim ready → submit (L2, billing officer)
    r = await client.post("/v1/claims/precheck", json={"invoice_id": inv["id"], "insurance_id": "INS-SYN-1",
                                                       "documents": ["diagnosis_code"]}, headers=BIL)
    assert r.json()["ready"] is True, r.json()
    r = await client.post(f"/v1/claims/{r.json()['claim_id']}/submit", headers=BIL)
    assert r.status_code == 200 and r.json()["status"] == "accepted"

    r = await client.get("/v1/stats/billing", headers=auth("admin"))
    assert r.status_code == 200 and "invoices_by_type" in r.json()
    assert (await client.get("/v1/stats/billing", headers=own)).status_code == 403


async def test_rbac_and_health(client):
    assert (await client.get(f"/v1/accounts/{uuid.uuid4()}/charges", headers=auth("patient"))).status_code == 403
    assert (await client.post("/v1/invoices", json={"account_id": str(uuid.uuid4())},
                              headers=auth("admin"))).status_code == 403
    assert (await client.get("/v1/invoices")).status_code == 401
    assert (await client.get(f"/v1/invoices/{uuid.uuid4()}", headers=BIL)).status_code == 404
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200
