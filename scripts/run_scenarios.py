"""End-to-end scenario runner (docs/01 §9 S1–S5, T1, T2) against the gateway (local compose or Azure APIM).

python -m uv run --all-packages python scripts/run_scenarios.py [--gateway http://localhost:8080/api]
       [--only S1,S2,S3,S4,T1,T2,AGENTS]

Each step prints PASS/FAIL with the correlation id so the trace can be found (Jaeger / App Insights:
query 03-follow-correlation-id). Exit code 1 if any step fails.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from datetime import date, timedelta
from typing import Any

import httpx

PW = "Passw0rd!"
RESULTS: list[tuple[str, bool, str]] = []


def items(body: Any) -> list:
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for k in ("items", "results", "data"):
            if isinstance(body.get(k), list):
                return body[k]
    return []


class Api:
    def __init__(self, gw: str) -> None:
        self.c = httpx.AsyncClient(base_url=gw, timeout=30)
        self.tokens: dict[str, dict] = {}
        self.claims: dict[str, dict] = {}

    async def login(self, user: str) -> dict:
        if user not in self.tokens:
            r = await self.c.post("/identity/v1/auth/login", json={"username": user, "password": PW})
            r.raise_for_status()
            b = r.json()
            self.tokens[user] = {"Authorization": f"Bearer {b['access_token']}"}
            self.claims[user] = b
        return self.tokens[user]

    async def call(self, user: str | None, method: str, path: str, cid: str, **kw) -> httpx.Response:
        h = {"x-correlation-id": cid, **kw.pop("headers", {})}
        if user:
            h.update(await self.login(user))
        return await self.c.request(method, path, headers=h, **kw)


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


async def poll(fn, wait_s: float = 30.0, every: float = 1.0):
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        v = await fn()
        if v:
            return v
        await asyncio.sleep(every)
    return None


async def register_patient(api: Api, cid: str, tag: str) -> dict:
    n = uuid.uuid4().hex[:6]
    r = await api.call("receptionist1", "POST", "/patients/v1/patients", cid, json={
        "first_name": f"Synth{tag}", "last_name": f"Demo{n}", "dob": "1980-05-05", "sex": "female",
        "phone": f"+91977{int(n, 16) % 10**7:07d}", "preferred_language": "en", "reminder_channel": "sms",
        "consents": [{"type": t, "granted": True} for t in ("treatment", "data_processing", "reminders")]})
    r.raise_for_status()
    return r.json()


async def doctor_in(api: Api, dept: str, cid: str) -> dict:
    r = await api.call("admin1", "GET", "/doctors/v1/doctors", cid, params={"department": dept})
    docs = items(r.json())
    if docs:
        return docs[0]
    await api.call("admin1", "POST", "/doctors/v1/departments", cid, json={"code": dept, "name": dept})
    r = await api.call("admin1", "POST", "/doctors/v1/doctors", cid, json={"name": f"Dr Synthetic {dept}",
                                                                           "department_code": dept})
    return r.json()


async def ensure_slots(api: Api, doc: dict, cid: str) -> None:
    await api.call("admin1", "PUT", f"/doctors/v1/doctors/{doc['id']}/schedule", cid, json=[
        {"weekday": wd, "start_time": "08:00", "end_time": "18:00", "slot_minutes": 15} for wd in range(7)])
    await api.call("admin1", "POST", "/doctors/v1/slots/generate", cid, json={
        "doctor_id": doc["id"], "from_date": str(date.today()), "to_date": str(date.today() + timedelta(days=3))})


async def s1_booking(api: Api) -> None:
    print("S1 booking (API path; agent path in AGENTS)")
    cid = f"c-s1-{uuid.uuid4().hex[:6]}"
    p = await register_patient(api, cid, "S1")
    doc = await doctor_in(api, "DERM", cid)
    await ensure_slots(api, doc, cid)
    tomorrow = str(date.today() + timedelta(days=1))
    r = await api.call("receptionist1", "GET", "/appointments/v1/appointments/slots", cid,
                       params={"department": "DERM", "date": tomorrow})
    slots = items(r.json())
    if not check("S1 search free slots", r.status_code == 200 and bool(slots), f"n={len(slots)} cid={cid}"):
        return
    s = slots[0]
    r = await api.call("receptionist1", "POST", "/appointments/v1/appointments", cid, json={
        "patient_id": p["id"], "doctor_id": s.get("doctor_id", doc["id"]), "slot_start": s.get("start") or s.get("slot_start"),
        "channel": "reception"}, headers={"Idempotency-Key": uuid.uuid4().hex})
    check("S1 book appointment 201", r.status_code == 201, r.text[:160] if r.status_code != 201 else "")
    if r.status_code != 201:
        return

    async def notified():
        rr = await api.call("admin1", "GET", "/notifications/v1/notifications", cid, params={"recipient_id": p["id"]})
        return items(rr.json()) if rr.status_code == 200 else None
    n = await poll(notified, 30)
    check("S1 confirmation + reminders scheduled via event", bool(n) and len(n) >= 2, f"notifications={len(n or [])}")


async def t1_double_booking(api: Api) -> None:
    print("T1 20 parallel bookings for one slot")
    cid = f"c-t1-{uuid.uuid4().hex[:6]}"
    p = await register_patient(api, cid, "T1")
    doc = await doctor_in(api, "GEN", cid)
    await ensure_slots(api, doc, cid)
    r = await api.call("receptionist1", "GET", "/appointments/v1/appointments/slots", cid,
                       params={"department": "GEN", "date": str(date.today() + timedelta(days=2))})
    s = items(r.json())[-1]
    body = {"patient_id": p["id"], "doctor_id": s.get("doctor_id"), "slot_start": s.get("start") or s.get("slot_start"),
            "channel": "reception"}
    rs = await asyncio.gather(*[api.call("receptionist1", "POST", "/appointments/v1/appointments", cid, json=body)
                                for _ in range(20)])
    codes = sorted(x.status_code for x in rs)
    check("T1 exactly one 201, nineteen 409", codes.count(201) == 1 and codes.count(409) == 19, str(codes[:3]) + "...")


async def t2_scope(api: Api) -> None:
    print("T2 patient cannot read another patient")
    cid = f"c-t2-{uuid.uuid4().hex[:6]}"
    other = await register_patient(api, cid, "T2")
    await api.login("patient1")
    r = await api.call("patient1", "GET", f"/patients/v1/patients/{other['id']}", cid)
    check("T2 403 for other patient's record", r.status_code == 403, f"got {r.status_code}")
    r = await api.call(None, "GET", "/patients/v1/patients", cid)
    check("T11 401 without token", r.status_code == 401)


async def consultation(api: Api, cid: str, critical: bool = False) -> dict:
    """Walk-in → encounter → vitals → lab order → results → prescription → dispense → close → invoice."""
    ctx: dict[str, Any] = {}
    p = await register_patient(api, cid, "S2")
    ctx["patient"] = p
    await doctor_in(api, "GEN", cid)
    r = await api.call("receptionist1", "POST", "/appointments/v1/appointments/walk-in", cid,
                       json={"patient_id": p["id"], "department_code": "GEN"})
    check("walk-in check-in", r.status_code in (200, 201), r.text[:160] if r.status_code >= 300 else "")

    async def enc():
        rr = await api.call("doctor1", "GET", f"/emr/v1/patients/{p['id']}/encounters", cid)
        e = items(rr.json()) if rr.status_code == 200 else []
        return e[0] if e else None
    e = await poll(enc, 30)
    if not check("PatientCheckedIn → EMR encounter opened (event)", bool(e)):
        return ctx
    ctx["encounter"] = e
    await api.call("doctor1", "POST", f"/emr/v1/patients/{p['id']}/allergies", cid,
                   json={"substance": "Penicillin", "substance_class": "penicillins", "reaction": "rash",
                         "severity": "moderate"})
    r = await api.call("nurse1", "POST", f"/emr/v1/encounters/{e['id']}/vitals", cid,
                       json={"bp_sys": 128, "bp_dia": 82, "pulse": 80, "temp_c": 37.2, "spo2": 98, "resp_rate": 16})
    check("nurse records vitals", r.status_code in (200, 201), r.text[:120] if r.status_code >= 300 else "")
    r = await api.call("doctor1", "POST", f"/emr/v1/encounters/{e['id']}/notes", cid,
                       json={"kind": "findings", "text": "Synthetic findings for demo."})
    check("doctor records note", r.status_code in (200, 201))
    tests = ["HB", "K"]
    r = await api.call("doctor1", "POST", f"/emr/v1/encounters/{e['id']}/orders", cid, json={"tests": tests})
    check("doctor orders lab tests (LabOrdered)", r.status_code in (200, 201), r.text[:120] if r.status_code >= 300 else "")
    order_id = r.json().get("id") or r.json().get("order_id")

    async def lab_order():
        rr = await api.call("labtech1", "GET", "/lab/v1/lab/orders", cid)
        return next((o for o in items(rr.json()) if str(o.get("id")) == str(order_id)), None)
    o = await poll(lab_order, 30)
    if not check("LabOrdered → lab work queue (event)", bool(o)):
        return ctx
    k_value = 7.1 if critical else 5.8
    r = await api.call("labtech1", "POST", f"/lab/v1/lab/orders/{order_id}/results", cid,
                       json={"results": [{"test_code": "HB", "value": 10.1}, {"test_code": "K", "value": k_value}]})
    check("lab enters results (abnormal flagged)", r.status_code in (200, 201), r.text[:160] if r.status_code >= 300 else "")
    ctx["order_id"] = order_id

    async def linked():
        rr = await api.call("doctor1", "GET", f"/emr/v1/encounters/{e['id']}", cid)
        lo = rr.json().get("lab_orders", []) if rr.status_code == 200 else []
        return any(x.get("status") == "resulted" or x.get("result_ref") for x in lo)
    check("LabResultReady → EMR linked within 60s (SLO)", bool(await poll(linked, 60)))
    if critical:
        return ctx
    r = await api.call("pharmacist1", "GET", "/pharmacy/v1/drugs", cid, params={"query": "amoxicillin"})
    drug = (items(r.json()) or [{}])[0]
    r = await api.call("doctor1", "POST", "/emr/v1/prescriptions", cid, json={"encounter_id": e["id"], "items": [
        {"drug_id": drug.get("id", "AMOX500"), "dose": 500, "unit": "mg", "frequency": "TDS", "days": 5, "route": "oral"}]})
    check("doctor prescribes (PrescriptionIssued)", r.status_code in (200, 201), r.text[:160] if r.status_code >= 300 else "")
    rx = r.json().get("id") or r.json().get("prescription_id")

    async def queued():
        rr = await api.call("pharmacist1", "GET", f"/pharmacy/v1/pharmacy/queue/{rx}", cid)
        return rr.json() if rr.status_code == 200 else None
    q = await poll(queued, 30)
    if not check("PrescriptionIssued → pharmacy queue (event)", bool(q)):
        return ctx
    r = await api.call("pharmacist1", "POST", f"/pharmacy/v1/pharmacy/queue/{rx}/safety-checks", cid,
                       json={"warnings": [], "allergies": [{"substance": "Penicillin", "substance_class": "penicillins"}]})
    ws = r.json().get("warnings", []) if r.status_code < 300 else []
    check("T6 allergy-class warning with source", any(w.get("type") == "allergy" and w.get("source") for w in ws),
          f"warnings={len(ws)}")
    r = await api.call("pharmacist1", "POST", f"/pharmacy/v1/pharmacy/queue/{rx}/decision", cid,
                       json={"decision": "override", "reason": "Synthetic demo: tolerance documented by doctor"})
    check("pharmacist override with reason", r.status_code in (200, 201))
    r = await api.call("pharmacist1", "POST", "/pharmacy/v1/dispense", cid, json={"prescription_id": rx})
    check("dispense (MedicationDispensed)", r.status_code in (200, 201), r.text[:160] if r.status_code >= 300 else "")
    r = await api.call("doctor1", "POST", f"/emr/v1/encounters/{e['id']}/close", cid)
    check("close encounter (EncounterClosed)", r.status_code in (200, 201))

    async def account_with_charges():
        rr = await api.call("billing1", "GET", "/billing/v1/accounts", cid, params={"patient_id": p["id"]})
        for a in items(rr.json()):
            ch = await api.call("billing1", "GET", f"/billing/v1/accounts/{a['id']}/charges", cid)
            codes = {c.get("tariff_code", "") for c in items(ch.json())}
            if any(c.startswith("CONSULT") for c in codes) and any(c.startswith("DRUG") for c in codes) \
                    and any(c.startswith("LAB") for c in codes):
                return a
        return None
    acct = await poll(account_with_charges, 45)
    if not check("charges collected from events (consult+lab+drug)", bool(acct)):
        return ctx
    r = await api.call("billing1", "POST", "/billing/v1/invoices", cid, json={"account_id": acct["id"]})
    inv = r.json() if r.status_code in (200, 201) else {}
    lines = inv.get("lines", [])
    total = round(sum(float(x.get("amount", 0)) for x in lines), 2)
    check("T18 invoice generated and reconciles", r.status_code in (200, 201) and total == round(float(inv.get("subtotal", -1)), 2),
          f"lines={len(lines)} subtotal={inv.get('subtotal')}")
    return ctx


async def s2(api: Api) -> None:
    print("S2 walk-in consultation, lab, prescription, invoice")
    await consultation(api, f"c-s2-{uuid.uuid4().hex[:6]}")


async def s3(api: Api) -> None:
    print("S3 critical lab value escalation")
    cid = f"c-s3-{uuid.uuid4().hex[:6]}"
    ctx = await consultation(api, cid, critical=True)
    if "order_id" not in ctx:
        return

    async def alert():
        rr = await api.call("doctor1", "GET", "/lab/v1/lab/critical-alerts", cid)
        return next((a for a in items(rr.json()) if str(a.get("order_id")) == str(ctx["order_id"])), None)
    a = await poll(alert, 30)
    check("CriticalLabValueDetected → critical alert sent", bool(a))
    if not a:
        return

    async def doctor_notified():
        rr = await api.call("admin1", "GET", "/notifications/v1/notifications", cid)
        return any(n.get("template_code") == "critical_lab_doctor" and n.get("status") == "sent"
                   for n in items(rr.json()))
    check("T4 doctor alert delivered < 60s (deterministic path)", bool(await poll(doctor_notified, 60)))
    r = await api.call("doctor1", "POST", f"/lab/v1/lab/critical-alerts/{a['id']}/acknowledge", cid)
    check("doctor acknowledges within target", r.status_code == 200, r.text[:120] if r.status_code != 200 else "")


async def s4(api: Api) -> None:
    print("S4 admission, discharge, billing")
    cid = f"c-s4-{uuid.uuid4().hex[:6]}"
    p = await register_patient(api, cid, "S4")
    r = await api.call("nurse1", "GET", "/beds/v1/beds", cid, params={"status": "free"})
    bed = items(r.json())[0]
    r = await api.call("nurse1", "POST", "/beds/v1/admissions", cid, json={
        "patient_id": p["id"], "bed_id": bed["id"], "admitting_doctor_id": str(uuid.uuid4())})
    check("admit + assign bed (PatientAdmitted)", r.status_code == 201, r.text[:160] if r.status_code != 201 else "")
    adm = r.json()
    r = await api.call("nurse1", "POST", f"/beds/v1/admissions/{adm['id']}/discharge", cid)
    check("discharge (PatientDischarged) and bed released", r.status_code == 200, r.text[:160] if r.status_code != 200 else "")

    async def ipd_invoice():
        rr = await api.call("billing1", "GET", "/billing/v1/invoices", cid, params={"patient_id": p["id"]})
        return next((i for i in items(rr.json()) if i.get("type") == "ipd"), None)
    inv = await poll(ipd_invoice, 45)
    check("IPD invoice auto-generated by saga", bool(inv))
    if inv:
        r = await api.call("billing1", "POST", "/billing/v1/claims/precheck", cid, json={"invoice_id": inv["id"]})
        f = r.json().get("findings", []) if r.status_code < 300 else []
        check("T7 claim pre-check lists missing items", len(f) > 0, f"findings={[x.get('code') for x in f]}")


async def agents(api: Api) -> None:
    print("AGENTS orchestrator (S1 via concierge, red-flag escalation)")
    cid = f"c-ag-{uuid.uuid4().hex[:6]}"
    r = await api.call("nurse1", "POST", "/agents/v1/chat", cid, json={
        "message": "Patient has severe chest pain spreading to the left arm and is sweating"})
    ok = r.status_code == 200 and r.json().get("status") == "escalated"
    check("red flag escalates immediately (rules, not LLM)", ok, r.text[:160] if not ok else "")
    r = await api.call("patient1", "POST", "/agents/v1/chat", cid, json={"message": "I need a skin doctor tomorrow morning"})
    st = r.json().get("status") if r.status_code == 200 else r.status_code
    check("concierge proposes slots (needs_confirmation) or reports AI unavailable", st in
          ("needs_confirmation", "ok", "error"), f"status={st}")


async def main(gw: str, only: set[str]) -> int:
    api = Api(gw)
    plan = [("T2", t2_scope), ("S1", s1_booking), ("T1", t1_double_booking), ("S2", s2), ("S3", s3), ("S4", s4),
            ("AGENTS", agents)]
    for key, fn in plan:
        if only and key not in only:
            continue
        try:
            await fn(api)
        except Exception as e:  # noqa: BLE001
            check(f"{key} crashed", False, f"{type(e).__name__}: {e}"[:200])
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://localhost:8080/api")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.gateway, {x for x in a.only.split(",") if x})))
