"""Pure lab rules: result flagging against reference ranges, synthetic catalogue seed data."""

from __future__ import annotations

from dataclasses import dataclass

FLAGS = ("normal", "low", "high", "critical_low", "critical_high")
CRITICAL_FLAGS = ("critical_low", "critical_high")
ORDER_STATUSES = ("ordered", "sample_collected", "in_progress", "resulted")
MANUAL_TRANSITIONS = {"ordered": {"sample_collected", "in_progress"}, "sample_collected": {"in_progress"},
                      "in_progress": set(), "resulted": set()}


@dataclass(frozen=True)
class Range:
    low: float | None
    high: float | None
    critical_low: float | None = None
    critical_high: float | None = None


def flag_value(value: float, r: Range) -> str:
    """Critical thresholds are inclusive (value at the threshold is critical); normal bounds are inclusive."""
    if r.critical_low is not None and value <= r.critical_low:
        return "critical_low"
    if r.critical_high is not None and value >= r.critical_high:
        return "critical_high"
    if r.low is not None and value < r.low:
        return "low"
    if r.high is not None and value > r.high:
        return "high"
    return "normal"


def is_abnormal(flags: list[str]) -> bool:
    return any(f != "normal" for f in flags)


def can_transition(current: str, new: str) -> bool:
    return new in MANUAL_TRANSITIONS.get(current, set())


# code, name, group, unit, price, low, high, critical_low, critical_high  (synthetic, not clinical guidance)
SEED_TESTS: list[tuple] = [
    ("HB", "Haemoglobin", "haematology", "g/dL", 150, 12.0, 16.0, 7.0, 20.0),
    ("WBC", "White cell count", "haematology", "10^9/L", 150, 4.0, 11.0, 2.0, 30.0),
    ("PLT", "Platelets", "haematology", "10^9/L", 150, 150.0, 400.0, 50.0, 1000.0),
    ("NA", "Sodium", "biochemistry", "mmol/L", 200, 135.0, 145.0, 120.0, 160.0),
    ("K", "Potassium", "biochemistry", "mmol/L", 200, 3.5, 5.1, 2.5, 6.5),
    ("GLU", "Glucose (fasting)", "biochemistry", "mmol/L", 120, 3.9, 7.8, 2.5, 25.0),
    ("CREAT", "Creatinine", "biochemistry", "umol/L", 250, 60.0, 110.0, None, 700.0),
    ("TROP", "Troponin I (hs)", "cardiac", "ng/L", 900, 0.0, 14.0, None, 100.0),
    ("ALT", "Alanine aminotransferase", "biochemistry", "U/L", 250, 7.0, 56.0, None, 1000.0),
    ("TSH", "Thyroid stimulating hormone", "endocrine", "mIU/L", 450, 0.4, 4.0, None, None),
]
