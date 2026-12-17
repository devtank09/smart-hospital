"""Pure billing rules (BIL-1, BIL-2, AG-6): tariffs, invoice totals, claim pre-check, mock insurer."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
DRUG_DEFAULT = "DRUG-DEFAULT"


def money(v) -> Decimal:
    return Decimal(str(v)).quantize(CENT, rounding=ROUND_HALF_UP)


# Deterministic drug ids shared by convention with pharmacy-service (uuid5 of the drug code), so a
# MedicationDispensed drug_id maps to a DRUG-<code> tariff without a cross-service call.
DRUG_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://smarthospital.local/drugs")


def drug_uuid(code: str) -> uuid.UUID:
    return uuid.uuid5(DRUG_NAMESPACE, code.upper())


DEPARTMENTS = {"DERM": ("Dermatology", "800.00"), "CARD": ("Cardiology", "1200.00"),
               "GEN": ("General Medicine", "500.00"), "ORTH": ("Orthopaedics", "1000.00"),
               "PED": ("Paediatrics", "600.00"), "ENT": ("ENT", "700.00"),
               "EMER": ("Emergency", "1500.00"), "NEURO": ("Neurology", "1200.00")}
LAB_TESTS = {"HB": ("Haemoglobin", "150.00"), "WBC": ("White cell count", "150.00"),
             "PLT": ("Platelet count", "150.00"), "NA": ("Sodium", "200.00"), "K": ("Potassium", "200.00"),
             "GLU": ("Glucose", "100.00"), "CREAT": ("Creatinine", "250.00"), "TROP": ("Troponin", "900.00"),
             "ALT": ("ALT", "300.00"), "TSH": ("TSH", "450.00")}
WARDS = {"GENERAL": "2000.00", "ICU": "12000.00", "PRIVATE": "5000.00", "PEDIATRIC": "2500.00"}
# Same synthetic catalogue codes/prices as pharmacy-service.
DRUGS = {"AMOX500": ("Amoxicillin 500 mg", "12.00"), "AUGM625": ("Amoxicillin-Clavulanate 625 mg", "25.00"),
         "PENV250": ("Phenoxymethylpenicillin 250 mg", "8.00"), "CEPH500": ("Cefalexin 500 mg", "15.00"),
         "AZIT500": ("Azithromycin 500 mg", "40.00"), "CLAR500": ("Clarithromycin 500 mg", "35.00"),
         "CIPR500": ("Ciprofloxacin 500 mg", "18.00"), "DOXY100": ("Doxycycline 100 mg", "10.00"),
         "IBUP400": ("Ibuprofen 400 mg", "3.00"), "DICL50": ("Diclofenac 50 mg", "4.00"),
         "NAPR250": ("Naproxen 250 mg", "5.00"), "ASPR75": ("Aspirin 75 mg", "1.50"),
         "PARA500": ("Paracetamol 500 mg", "1.00"), "WARF5": ("Warfarin 5 mg", "6.00"),
         "APIX5": ("Apixaban 5 mg", "30.00"), "ATOR20": ("Atorvastatin 20 mg", "7.00"),
         "SIMV20": ("Simvastatin 20 mg", "5.00"), "AMLO5": ("Amlodipine 5 mg", "4.00"),
         "METF500": ("Metformin 500 mg", "2.50"), "OMEP20": ("Omeprazole 20 mg", "3.50"),
         "SALB100": ("Salbutamol inhaler 100 mcg", "120.00"), "CETI10": ("Cetirizine 10 mg", "2.00")}
DRUG_CODE_BY_ID = {str(drug_uuid(c)): c for c in DRUGS}


@dataclass(frozen=True)
class SeedTariff:
    code: str
    description: str
    price: Decimal
    claim_code: str | None


def seed_tariffs(default_drug_price: str = "10.00") -> list[SeedTariff]:
    out = [SeedTariff(f"CONSULT-{c}", f"Consultation - {n}", money(p), f"CC-CONS-{c}")
           for c, (n, p) in DEPARTMENTS.items()]
    out += [SeedTariff(f"LAB-{c}", f"Lab test - {n}", money(p), f"CC-LAB-{c}") for c, (n, p) in LAB_TESTS.items()]
    out += [SeedTariff(f"BED-{w}-DAY", f"Bed day - {w.lower()} ward", money(p), f"CC-BED-{w}")
            for w, p in WARDS.items()]
    out += [SeedTariff(f"DRUG-{c}", f"Medication - {n}", money(p), f"CC-DRUG-{c}") for c, (n, p) in DRUGS.items()]
    # Unknown drugs are charged at a default unit price and carry no claim code (flagged by the pre-check).
    out.append(SeedTariff(DRUG_DEFAULT, "Medication - other", money(default_drug_price), None))
    return out


def bed_tariff_code(ward_type: str) -> str:
    return f"BED-{(ward_type or 'general').strip().upper()}-DAY"


def drug_tariff_code(drug_id: str) -> str:
    code = DRUG_CODE_BY_ID.get(str(drug_id))
    return f"DRUG-{code}" if code else DRUG_DEFAULT


def invoice_number(year: int, seq: int) -> str:
    return f"INV-{year}-{seq:06d}"


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    tax: Decimal
    total: Decimal


def compute_totals(line_amounts: list[Decimal], tax_rate: Decimal) -> Totals:
    """Invariant (T18): subtotal == sum(lines); total == subtotal + tax. Medical services default to 0 tax."""
    subtotal = money(sum((money(a) for a in line_amounts), Decimal("0")))
    tax = money(subtotal * Decimal(str(tax_rate)))
    return Totals(subtotal, tax, money(subtotal + tax))


def payment_status(total: Decimal, paid: Decimal) -> str:
    if paid <= 0:
        return "issued"
    return "paid" if paid >= total else "partially_paid"


def precheck(invoice_type: str, total: Decimal, lines: list[dict], documents: list[str],
             insurance_id: str | None, policy_cap: Decimal) -> list[dict]:
    """Deterministic claim pre-check (BIL-2 / T7). Returns ``[{code, message, missing_item?}]``."""
    docs = {d.strip().lower() for d in documents}
    findings: list[dict] = []
    if invoice_type == "ipd" and "discharge_summary" not in docs:
        findings.append({"code": "MISSING_DISCHARGE_SUMMARY", "message": "An approved discharge summary is required "
                         "for an inpatient claim.", "missing_item": "discharge_summary"})
    if "diagnosis_code" not in docs:
        findings.append({"code": "MISSING_DIAGNOSIS_CODE", "message": "An approved diagnosis code is required.",
                         "missing_item": "diagnosis_code"})
    if not insurance_id and "insurance_id" not in docs:
        findings.append({"code": "MISSING_INSURANCE_ID", "message": "The patient's insurance id is missing.",
                         "missing_item": "insurance_id"})
    for ln in lines:
        if not ln.get("claim_code"):
            findings.append({"code": "LINE_WITHOUT_CLAIM_CODE",
                             "message": f"Line '{ln.get('description')}' has no claim code.",
                             "missing_item": f"claim_code:{ln.get('tariff_code')}"})
    if money(total) > money(policy_cap):
        findings.append({"code": "AMOUNT_OVER_POLICY_CAP",
                         "message": f"Invoice total {money(total)} exceeds the policy cap {money(policy_cap)}."})
    return findings


def mock_insurer_submit(invoice_number_: str, total: Decimal, findings: list[dict],
                        policy_cap: Decimal) -> dict:
    """In-service mock of ``POST /mock-insurer/v1/claims``: deterministic accept/reject."""
    ref = "MI-" + hashlib.sha256(invoice_number_.encode()).hexdigest()[:10].upper()
    if findings or money(total) > money(policy_cap):
        return {"status": "rejected", "insurer_ref": ref, "reason": "Claim incomplete or over cap"}
    return {"status": "accepted", "insurer_ref": ref, "approved_amount": str(money(total))}
