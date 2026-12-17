"""Synthetic data seeder (docs/09 §5). Seeds THROUGH THE GATEWAY APIs so domain events fire.
Static reference data (drugs, lab tests, wards/beds, tariffs) is seeded by the owning services at startup.

All people are fictional; names are composed from fixed syllable lists with a fixed seed (no real data).

Usage: python -m uv run --all-packages python data/seed.py [--gateway http://localhost:8080/api]
        [--patients 500] [--doctors 30] [--days 14]
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
from datetime import date, timedelta

import httpx

SEED = 42
DEPARTMENTS = [("GEN", "General Medicine"), ("DERM", "Dermatology"), ("CARD", "Cardiology"),
               ("ORTH", "Orthopaedics"), ("PED", "Paediatrics"), ("ENT", "ENT"), ("NEURO", "Neurology"),
               ("EMER", "Emergency")]
FIRST = ["Aru", "Bel", "Cira", "Davi", "Eshan", "Fara", "Gopi", "Hema", "Indu", "Jai", "Kavi", "Lina", "Mira",
         "Niko", "Omi", "Pari", "Quin", "Ravi", "Sana", "Tara", "Uma", "Vani", "Wren", "Yash", "Zoya"]
LAST = ["Synthar", "Fictora", "Mockwal", "Testani", "Samplee", "Demovar", "Placeholt", "Nomira", "Avatar",
        "Pseudon"]
PASSWORD = "Passw0rd!"


def name(rng: random.Random) -> tuple[str, str]:
    return rng.choice(FIRST), rng.choice(LAST)


async def login(c: httpx.AsyncClient, user: str, pw: str) -> dict:
    r = await c.post("/identity/v1/auth/login", json={"username": user, "password": pw})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def main(gw: str, n_patients: int, n_doctors: int, days: int, pw: str) -> int:
    rng = random.Random(SEED)
    async with httpx.AsyncClient(base_url=gw, timeout=30) as c:
        admin = await login(c, "admin1", pw)
        rec = await login(c, "receptionist1", pw)

        for code, nm in DEPARTMENTS:
            r = await c.post("/doctors/v1/departments", json={"code": code, "name": nm}, headers=admin)
            if r.status_code not in (201, 409):
                print("department", code, r.status_code, r.text)
                return 1
        existing = (await c.get("/doctors/v1/doctors", params={"page_size": 100}, headers=admin)).json()
        doctors = existing["items"]
        start = date.today()
        for i in range(len(doctors), n_doctors):
            dept = DEPARTMENTS[i % len(DEPARTMENTS)][0]
            first, last = name(rng)
            r = await c.post("/doctors/v1/doctors", headers=admin, json={
                "name": f"Dr {first} {last}", "department_code": dept, "staff_id": f"D-{i + 1:03d}",
                "specialty": dict(DEPARTMENTS)[dept]})
            r.raise_for_status()
            doctors.append(r.json())
        for d in doctors:
            await c.put(f"/doctors/v1/doctors/{d['id']}/schedule", headers=admin, json=[
                {"weekday": wd, "start_time": "09:00", "end_time": "13:00", "slot_minutes": 15} for wd in range(7)])
            r = await c.post("/doctors/v1/slots/generate", headers=admin, json={
                "doctor_id": d["id"], "from_date": str(start), "to_date": str(start + timedelta(days=days))})
            r.raise_for_status()
        print(f"doctors={len(doctors)} with slots for {days} days")

        created = dup = 0
        first_patient = None
        for i in range(n_patients):
            first, last = name(rng)
            body = {"first_name": first, "last_name": f"{last}{i}", "dob": str(date(1950, 1, 1) + timedelta(days=rng.randint(0, 25000))),
                    "sex": rng.choice(["female", "male"]), "phone": f"+9190000{i:05d}",
                    "email": f"patient{i}@example.invalid", "preferred_language": "en",
                    "reminder_channel": rng.choice(["sms", "email"]),
                    "consents": [{"type": t, "granted": True} for t in
                                 ("treatment", "data_processing", "reminders", "ai_assistance")]}
            r = await c.post("/patients/v1/patients", json=body, headers=rec)
            if r.status_code == 201:
                created += 1
                first_patient = first_patient or r.json()
            elif r.status_code == 409:
                dup += 1
            else:
                print("patient", r.status_code, r.text[:200])
                return 1
        print(f"patients created={created} existing={dup}")

        if first_patient:  # link the demo login 'patient1' to a real patient record
            r = await c.post("/identity/v1/users", headers=admin, json={
                "username": "patient_demo", "password": pw, "role": "patient", "patient_id": first_patient["id"]})
            print("patient_demo user:", r.status_code)
        d0 = next((d for d in doctors if d.get("department_code") == "GEN"), doctors[0])
        r = await c.post("/identity/v1/users", headers=admin, json={
            "username": "doctor_demo", "password": pw, "role": "doctor", "staff_id": d0["id"]})
        print("doctor_demo user:", r.status_code, "(staff_id = doctor id", d0["id"], ")")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://localhost:8080/api")
    ap.add_argument("--patients", type=int, default=500)
    ap.add_argument("--doctors", type=int, default=30)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--password", default=PASSWORD)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.gateway, a.patients, a.doctors, a.days, a.password)))
