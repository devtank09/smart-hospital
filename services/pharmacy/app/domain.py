"""Pure pharmacy rules (PHA-1, AG-5): allergy-class check, dose check, dispense quantity, grounding filter.

All functions are deterministic and side-effect free so they can be unit-tested without a database.
"""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal

# Deterministic drug ids: uuid5 of the drug code. The synthetic catalogue (and billing's DRUG-<code> tariffs)
# use the same convention so a MedicationDispensed drug_id can be priced without a cross-service lookup.
DRUG_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://smarthospital.local/drugs")


def drug_uuid(code: str) -> uuid.UUID:
    return uuid.uuid5(DRUG_NAMESPACE, code.upper())


@dataclass(frozen=True)
class SeedDrug:
    code: str
    name: str
    generic_name: str
    category: str
    drug_class: str
    form: str
    strength: str
    max_daily_dose: Decimal | None
    unit: str
    price: Decimal
    reorder_level: int
    stock: int


def _d(code, name, generic, category, drug_class, form, strength, max_daily, unit, price, reorder, stock):
    return SeedDrug(code, name, generic, category, drug_class, form, strength,
                    Decimal(str(max_daily)) if max_daily is not None else None, unit, Decimal(price), reorder,
                    stock)


# Synthetic catalogue (not real prescribing guidance).
SEED_DRUGS: list[SeedDrug] = [
    _d("AMOX500", "Amoxicillin 500 mg", "amoxicillin", "antibiotic", "penicillins", "capsule", "500 mg", 3000,
       "mg", "12.00", 50, 500),
    _d("AUGM625", "Amoxicillin-Clavulanate 625 mg", "amoxicillin/clavulanic acid", "antibiotic", "penicillins",
       "tablet", "625 mg", 1875, "mg", "25.00", 40, 300),
    _d("PENV250", "Phenoxymethylpenicillin 250 mg", "phenoxymethylpenicillin", "antibiotic", "penicillins",
       "tablet", "250 mg", 2000, "mg", "8.00", 30, 200),
    _d("CEPH500", "Cefalexin 500 mg", "cefalexin", "antibiotic", "cephalosporins", "capsule", "500 mg", 4000,
       "mg", "15.00", 30, 250),
    _d("AZIT500", "Azithromycin 500 mg", "azithromycin", "antibiotic", "macrolides", "tablet", "500 mg", 500,
       "mg", "40.00", 20, 150),
    _d("CLAR500", "Clarithromycin 500 mg", "clarithromycin", "antibiotic", "macrolides", "tablet", "500 mg",
       1000, "mg", "35.00", 20, 150),
    _d("CIPR500", "Ciprofloxacin 500 mg", "ciprofloxacin", "antibiotic", "fluoroquinolones", "tablet", "500 mg",
       1500, "mg", "18.00", 25, 200),
    _d("DOXY100", "Doxycycline 100 mg", "doxycycline", "antibiotic", "tetracyclines", "capsule", "100 mg", 200,
       "mg", "10.00", 25, 200),
    _d("IBUP400", "Ibuprofen 400 mg", "ibuprofen", "analgesic", "nsaids", "tablet", "400 mg", 2400, "mg", "3.00",
       100, 1000),
    _d("DICL50", "Diclofenac 50 mg", "diclofenac", "analgesic", "nsaids", "tablet", "50 mg", 150, "mg", "4.00",
       60, 600),
    _d("NAPR250", "Naproxen 250 mg", "naproxen", "analgesic", "nsaids", "tablet", "250 mg", 1250, "mg", "5.00",
       40, 400),
    _d("ASPR75", "Aspirin 75 mg", "acetylsalicylic acid", "cardiovascular", "nsaids", "tablet", "75 mg", 300,
       "mg", "1.50", 100, 1000),
    _d("PARA500", "Paracetamol 500 mg", "paracetamol", "analgesic", "analgesics", "tablet", "500 mg", 4000, "mg",
       "1.00", 200, 2000),
    _d("WARF5", "Warfarin 5 mg", "warfarin", "anticoagulant", "anticoagulants", "tablet", "5 mg", 15, "mg",
       "6.00", 50, 60),
    _d("APIX5", "Apixaban 5 mg", "apixaban", "anticoagulant", "anticoagulants", "tablet", "5 mg", 10, "mg",
       "30.00", 30, 200),
    _d("ATOR20", "Atorvastatin 20 mg", "atorvastatin", "cardiovascular", "statins", "tablet", "20 mg", 80, "mg",
       "7.00", 60, 600),
    _d("SIMV20", "Simvastatin 20 mg", "simvastatin", "cardiovascular", "statins", "tablet", "20 mg", 40, "mg",
       "5.00", 60, 500),
    _d("AMLO5", "Amlodipine 5 mg", "amlodipine", "cardiovascular", "calcium_channel_blockers", "tablet", "5 mg",
       10, "mg", "4.00", 60, 500),
    _d("METF500", "Metformin 500 mg", "metformin", "antidiabetic", "biguanides", "tablet", "500 mg", 2000, "mg",
       "2.50", 100, 1000),
    _d("OMEP20", "Omeprazole 20 mg", "omeprazole", "gastrointestinal", "proton_pump_inhibitors", "capsule",
       "20 mg", 40, "mg", "3.50", 60, 600),
    _d("SALB100", "Salbutamol inhaler 100 mcg", "salbutamol", "respiratory", "beta2_agonists", "inhaler",
       "100 mcg", 800, "mcg", "120.00", 10, 50),
    _d("CETI10", "Cetirizine 10 mg", "cetirizine", "antihistamine", "antihistamines", "tablet", "10 mg", 10, "mg",
       "2.00", 50, 400),
]

# Administrations per day for common prescription frequency abbreviations.
FREQUENCY_PER_DAY: dict[str, int] = {"OD": 1, "QD": 1, "DAILY": 1, "HS": 1, "NOCTE": 1, "PRN": 1, "STAT": 1,
                                     "BD": 2, "BID": 2, "TDS": 3, "TID": 3, "QID": 4, "QDS": 4}


def frequency_per_day(frequency: str) -> int:
    """Map ``OD/BD/TDS/QID`` (and aliases) to administrations per day. ``"3x/day"``-style strings use the
    leading number; anything unknown is treated as once daily (pharmacist reviews every queue item anyway)."""
    f = (frequency or "").strip().upper()
    if f in FREQUENCY_PER_DAY:
        return FREQUENCY_PER_DAY[f]
    m = re.match(r"(\d+)", f)
    return max(1, int(m.group(1))) if m else 1


def strength_value(strength: str) -> float | None:
    """Leading number of a strength string, e.g. ``"500 mg"`` → 500."""
    m = re.match(r"\s*(\d+(?:\.\d+)?)", strength or "")
    return float(m.group(1)) if m else None


def units_per_administration(dose: float, unit: str, drug_strength: str, drug_unit: str) -> int:
    """Dispensable units (tablets/capsules/puffs) per administration: ``ceil(dose / strength)`` when the dose
    unit matches the drug's unit, else the dose is taken as a unit count."""
    sv = strength_value(drug_strength)
    if sv and unit and drug_unit and unit.strip().lower() == drug_unit.strip().lower():
        return max(1, math.ceil(dose / sv - 1e-9))
    return max(1, math.ceil(dose))


def dispense_quantity(dose: float, unit: str, frequency: str, days: int, drug_strength: str,
                      drug_unit: str) -> int:
    """Approximate quantity to dispense = units per administration × frequency per day × days.
    ``STAT`` is a single administration regardless of days."""
    per_admin = units_per_administration(dose, unit, drug_strength, drug_unit)
    if (frequency or "").strip().upper() == "STAT":
        return per_admin
    return per_admin * frequency_per_day(frequency) * max(1, int(days))


ALLERGY_SOURCE = {"doc_id": "rule:allergy-class", "title": "Allergy class rule"}
DOSE_SOURCE = {"doc_id": "rule:max-daily-dose", "title": "Drug catalogue maximum daily dose"}
STOCK_SOURCE = {"doc_id": "rule:stock-level", "title": "Pharmacy stock level"}


def _norm(v: str | None) -> str:
    return (v or "").strip().lower().replace(" ", "_").replace("-", "_")


def check_allergy(items: list[dict], allergies: list[dict]) -> list[dict]:
    """Deterministic allergy-class rule (docs/03 §7): an item's ``drug_class`` equal to an allergy's
    ``substance_class`` → a ``high`` severity warning with a rule source.

    ``items``: ``[{drug_id, drug_name?, drug_class}]``; ``allergies``: ``[{substance?, substance_class}]``.
    """
    classes = {_norm(a.get("substance_class")) for a in allergies if a.get("substance_class")}
    out: list[dict] = []
    for it in items:
        dc = _norm(it.get("drug_class"))
        if dc and dc in classes:
            label = it.get("drug_name") or it.get("drug_id")
            out.append({"type": "allergy", "severity": "high",
                        "message": f"{label} belongs to drug class '{dc}', which matches a recorded allergy class.",
                        "source": {**ALLERGY_SOURCE, "chunk": f"drug_class={dc} matches substance_class={dc}"},
                        "drug_id": str(it.get("drug_id"))})
    return out


def check_dose(items: list[dict]) -> list[dict]:
    """Daily dose above the catalogue maximum → ``medium`` warning. Items: ``[{drug_id, drug_name, dose, unit,
    frequency, drug_unit, max_daily_dose}]``; only compared when the units match."""
    out: list[dict] = []
    for it in items:
        mx = it.get("max_daily_dose")
        if mx is None or _norm(it.get("unit")) != _norm(it.get("drug_unit")):
            continue
        daily = float(it["dose"]) * frequency_per_day(it.get("frequency", ""))
        if daily > float(mx):
            out.append({"type": "dose", "severity": "medium",
                        "message": f"{it.get('drug_name')} daily dose {daily:g} {it.get('unit')} exceeds the "
                                   f"catalogue maximum of {float(mx):g}.",
                        "source": {**DOSE_SOURCE, "chunk": f"max_daily_dose={float(mx):g} {it.get('unit')}"},
                        "drug_id": str(it.get("drug_id"))})
    return out


def check_stock(items: list[dict]) -> list[dict]:
    """Required quantity above the available stock → ``medium`` warning. Items: ``[{drug_id, drug_name, qty,
    available}]``."""
    return [{"type": "stock", "severity": "medium",
             "message": f"{it.get('drug_name')}: {it['qty']} required, {it['available']} in stock.",
             "source": {**STOCK_SOURCE, "chunk": f"available={it['available']}"},
             "drug_id": str(it.get("drug_id"))}
            for it in items if it["qty"] > it["available"]]


def is_grounded(warning: dict) -> bool:
    """Grounding rule (docs/05 §6): a warning must cite a source with a doc_id and a title."""
    src = warning.get("source")
    return isinstance(src, dict) and bool(src.get("doc_id")) and bool(src.get("title"))


def crossed_reorder(before: int, after: int, reorder_level: int) -> bool:
    """True only when this decrement takes the level from above the reorder level to at/below it."""
    return before > reorder_level >= after
