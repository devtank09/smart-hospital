"""BED-1 tests: seed, admit/transfer/discharge/cancel events, occupancy, T15 concurrency, RBAC."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.db_models import Admission
from app.domain import bed_days, can_cancel
from sh_common.models import Outbox
from sh_common.testing import auth

NURSE = auth("nurse")
DOCTOR = auth("doctor")
ADMIN = auth("admin")


def test_domain_rules():
    t0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert bed_days(t0, t0 + timedelta(hours=3)) == 1
    assert bed_days(t0, t0 + timedelta(days=2, minutes=1)) == 3
    assert can_cancel(t0, t0 + timedelta(hours=2)) and not can_cancel(t0, t0 + timedelta(hours=2, seconds=1))


async def _free_bed(client, ward="GEN-A", skip=0) -> str:
    r = await client.get("/v1/beds", params={"ward": ward, "status": "free"}, headers=NURSE)
    return r.json()["items"][skip]["id"]


async def _admit(client, bed_id, patient_id=None):
    return await client.post("/v1/admissions", headers=NURSE, json={
        "patient_id": patient_id or str(uuid.uuid4()), "bed_id": bed_id,
        "admitting_doctor_id": str(uuid.uuid4())})


async def _events(client, event_type: str) -> list[dict]:
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(Outbox).where(Outbox.event_type == event_type))).scalars().all()
    return [r.payload for r in rows]


async def test_seed_and_wards(client):
    r = await client.get("/v1/wards", headers=auth("receptionist"))
    wards = r.json()["items"]
    assert len(wards) == 6 and sum(w["capacity"] for w in wards) == 300
    r = await client.get("/v1/beds", headers=auth("system"))
    assert r.json()["total"] == 300


async def test_admit_transfer_discharge_flow(client):
    bed = await _free_bed(client, "ICU")
    pid = str(uuid.uuid4())
    r = await _admit(client, bed, pid)
    assert r.status_code == 201, r.text
    adm = r.json()
    assert adm["ward_code"] == "ICU" and adm["ward_type"] == "icu"
    ev = [e for e in await _events(client, "PatientAdmitted") if e["data"]["admission_id"] == adm["id"]]
    assert len(ev) == 1 and ev[0]["data"]["ward_code"] == "ICU" and ev[0]["patient_ref"].startswith("p_")

    # occupied bed cannot be set free; same patient cannot be admitted twice
    r = await client.put(f"/v1/beds/{bed}", json={"status": "free"}, headers=NURSE)
    assert r.status_code == 409 and r.json()["error"]["code"] == "DB_CONFLICT"
    r = await _admit(client, await _free_bed(client, "GEN-B"), pid)
    assert r.status_code == 409

    to_bed = await _free_bed(client, "PVT")
    r = await client.post(f"/v1/admissions/{adm['id']}/transfer", json={"to_bed_id": to_bed}, headers=NURSE)
    assert r.status_code == 200, r.text
    assert r.json()["bed_id"] == to_bed and r.json()["ward_type"] == "private"
    ev = [e for e in await _events(client, "PatientTransferred") if e["data"]["admission_id"] == adm["id"]]
    assert ev[0]["data"]["from_bed_id"] == bed and ev[0]["data"]["to_bed_id"] == to_bed
    r = await client.get("/v1/beds", params={"ward": "ICU", "status": "cleaning"}, headers=NURSE)
    assert bed in [b["id"] for b in r.json()["items"]]

    r = await client.post(f"/v1/admissions/{adm['id']}/discharge", headers=DOCTOR)
    assert r.status_code == 200 and r.json()["bed_days"] == 1
    ev = [e for e in await _events(client, "PatientDischarged") if e["data"]["admission_id"] == adm["id"]]
    assert ev[0]["data"]["bed_days"] == 1 and ev[0]["data"]["ward_type"] == "private"
    r = await client.get("/v1/beds", params={"ward": "PVT", "status": "cleaning"}, headers=NURSE)
    assert to_bed in [b["id"] for b in r.json()["items"]]
    r = await client.put(f"/v1/beds/{to_bed}", json={"status": "free"}, headers=ADMIN)
    assert r.status_code == 200 and r.json()["status"] == "free"
    r = await client.post(f"/v1/admissions/{adm['id']}/discharge", headers=DOCTOR)
    assert r.status_code == 409

    r = await client.get("/v1/admissions", params={"patient_id": pid}, headers=DOCTOR)
    assert [a["status"] for a in r.json()["items"]] == ["discharged"]


async def test_occupancy(client):
    before = {w["ward_code"]: w for w in (await client.get("/v1/occupancy", headers=ADMIN)).json()["items"]}
    assert before["PED"]["capacity"] == 40
    for i in range(4):
        assert (await _admit(client, await _free_bed(client, "PED", 0))).status_code == 201, i
    r = await client.get("/v1/occupancy", headers=auth("system"))
    ped = [w for w in r.json()["items"] if w["ward_code"] == "PED"][0]
    assert ped["occupied"] == before["PED"]["occupied"] + 4
    assert ped["ratio"] == round(ped["occupied"] / 40, 4)
    from app.occupancy import SNAPSHOT

    assert SNAPSHOT["PED"] == ped["ratio"]
    assert (await client.get("/v1/occupancy", headers=auth("receptionist"))).status_code == 403


async def test_t15_concurrent_admissions_same_bed(client):
    bed = await _free_bed(client, "GEN-B", 3)
    r1, r2 = await asyncio.gather(_admit(client, bed), _admit(client, bed))
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]
    loser = r1 if r1.status_code == 409 else r2
    assert loser.json()["error"]["code"] == "DB_CONFLICT"


async def test_cancel_within_two_hours(client):
    r = await _admit(client, await _free_bed(client, "EMR-OBS"))
    adm = r.json()
    r = await client.post(f"/v1/admissions/{adm['id']}/cancel", json={"reason_code": "wrong_patient"},
                          headers=NURSE)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    ev = [e for e in await _events(client, "AdmissionCancelled") if e["data"]["admission_id"] == adm["id"]]
    assert len(ev) == 1 and ev[0]["data"]["reason_code"] == "wrong_patient"
    r = await client.get("/v1/beds", params={"ward": "EMR-OBS"}, headers=NURSE)
    assert [b for b in r.json()["items"] if b["id"] == adm["bed_id"]][0]["status"] == "free"

    # older than 2h -> 409
    r = await _admit(client, await _free_bed(client, "EMR-OBS"))
    adm2 = r.json()
    async with client.app.state.ctx.db.sessionmaker() as s:
        await s.execute(update(Admission).where(Admission.id == uuid.UUID(adm2["id"]))
                        .values(admitted_at=datetime.now(UTC) - timedelta(hours=3)))
        await s.commit()
    r = await client.post(f"/v1/admissions/{adm2['id']}/cancel", headers=auth("admin"))
    assert r.status_code == 409


async def test_rbac(client):
    bed = await _free_bed(client, "GEN-A")
    r = await client.post("/v1/admissions", headers=auth("receptionist"), json={
        "patient_id": str(uuid.uuid4()), "bed_id": bed, "admitting_doctor_id": str(uuid.uuid4())})
    assert r.status_code == 403
    assert (await client.get("/v1/beds", headers=auth("patient"))).status_code == 403
    assert (await client.get("/v1/wards")).status_code == 401
    assert (await client.put(f"/v1/beds/{bed}", json={"status": "occupied"}, headers=NURSE)).status_code == 422
    assert (await client.get("/health")).json()["status"] == "ok"
