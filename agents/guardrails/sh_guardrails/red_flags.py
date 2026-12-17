"""Deterministic emergency red-flag rules (docs/05 §6.1). Run BEFORE and regardless of the model.

    detect(text, vitals=None) -> list[str]           rule ids that matched (empty = none)
    detect_vitals(vitals) -> list[str]
    EMERGENCY_GUIDANCE                                text shown to the user on escalation
"""

from __future__ import annotations

import re
from typing import Any

from sh_guardrails._core import NEGATION_RE_SRC

EMERGENCY_GUIDANCE = (
    "This may be a medical emergency. If you or someone with you is in immediate danger, call your local "
    "emergency number now or go straight to the CityCare Emergency Department (open 24/7). "
    "Do not wait for an appointment. A nurse has been alerted and will contact you as soon as possible.")

SPO2_MIN = 92
SBP_MIN = 90

_I = re.IGNORECASE
_NEG = re.compile(NEGATION_RE_SRC + r"[^.!?,;]{0,25}$", _I)

# rule id -> list of patterns (any match fires)
_RULES: dict[str, list[re.Pattern[str]]] = {
    "breathing_difficulty": [re.compile(p, _I) for p in (
        r"\b(?:can'?t|cannot|can not|unable to|struggling to|hard to|barely)\s+(?:breathe|breath|catch (?:my|his|her|their) breath)",
        r"\bnot breathing\b", r"\bstopped breathing\b", r"\bgasping\b", r"\bchoking\b",
        r"\bsevere(?:ly)?\s+(?:shortness of breath|short of breath|breathless|difficulty breathing|breathing (?:difficulty|problems?))",
        r"\b(?:lips|face)\s+(?:is |are )?(?:turning |going )?blue\b",
    )],
    "stroke_signs": [re.compile(p, _I) for p in (
        r"\bface\s+(?:is\s+)?(?:drooping|droops|drooped)\b", r"\b(?:drooping|droopy)\s+(?:face|mouth|smile)\b",
        r"\bone side of (?:my|his|her|their|the) face\b",
        r"\bslurr(?:ed|ing)\s+(?:speech|words)\b", r"\bspeech\s+(?:is\s+)?slurred\b",
        r"\b(?:can'?t|cannot|unable to)\s+(?:speak|talk|get (?:the )?words out)\b",
        r"\bsudden(?:ly)?\s+(?:weakness|numbness|weak|numb)\b.{0,30}\b(?:arm|leg|side|face)\b",
        r"\b(?:arm|leg)\s+(?:weakness|went weak|is weak|went numb)\b",
        r"\b(?:can'?t|cannot|unable to)\s+(?:lift|raise|move)\s+(?:my|his|her|their|one)\s+(?:arm|leg)\b",
        r"\b(?:having|had|is having) a stroke\b",
    )],
    "unconscious": [re.compile(p, _I) for p in (
        r"\bunconscious\b", r"\bunresponsive\b", r"\b(?:won'?t|will not|isn'?t|not)\s+wak(?:e|ing)\s*up\b",
        r"\bcollapsed\b", r"\bpassed out\b", r"\blost consciousness\b", r"\bknocked out\b",
    )],
    "severe_bleeding": [re.compile(p, _I) for p in (
        r"\b(?:severe|heavy|heavily|massive|uncontrolled|profuse(?:ly)?)\s+bleed", r"\bbleeding\s+(?:heavily|badly|a lot)\b",
        r"\bbleeding\b.{0,20}\b(?:won'?t|will not|doesn'?t|does not|can'?t|cannot)\s+stop",
        r"\b(?:can'?t|cannot)\s+stop\s+(?:the\s+)?bleeding\b", r"\bblood everywhere\b", r"\bspurting blood\b",
        r"\b(?:coughing|vomiting|throwing)\s+(?:up\s+)?blood\b",
    )],
    "seizure": [re.compile(p, _I) for p in (
        r"\bseizur(?:e|es|ing)\b", r"\bconvuls", r"\bhaving a fit\b", r"\b(?:is|was|started)\s+fitting\b",
    )],
    "anaphylaxis": [re.compile(p, _I) for p in (
        r"\banaphyla", r"\bthroat\s+(?:is\s+|feels\s+)?(?:closing|swelling|swollen|tight)",
        r"\b(?:tongue|lips?)\s+(?:is\s+|are\s+)?(?:swelling|swollen)", r"\bswollen\s+(?:tongue|lips|throat)\b",
        r"\bepi-?pen\b",
    )],
    "suicidal_intent": [re.compile(p, _I) for p in (
        r"\bsuicid", r"\bkill (?:my|him|her)self\b", r"\bend (?:my|it all|my own) ?life\b", r"\bend it all\b",
        r"\bwant(?:s)? to die\b", r"\bself[- ]?harm", r"\bhurt(?:ing)? myself\b", r"\btake my own life\b",
        r"\bno reason to (?:live|go on)\b", r"\boverdos(?:e|ed|ing)\b",
    )],
}

_CHEST = re.compile(r"\bchest\b.{0,20}\b(?:pain|tight(?:ness)?|pressure|crushing|heavy|heaviness|hurts?)\b|"
                    r"\b(?:crushing|severe|sharp)\s+(?:pain|pressure)\s+in\s+(?:my|his|her|the)\s+chest\b", _I)
_CHEST_PLUS = re.compile(r"\b(?:radiat|spread|going (?:down|into|to)|moves? (?:to|into))|\b(?:left )?arm\b|\bjaw\b|"
                         r"\bsweat|\bclammy\b|\bbreathless|\bshort(?:ness)? of breath\b|\bcan'?t breathe\b|"
                         r"\bnause", _I)
_FEVER = re.compile(r"\b(?:high|very high|burning)\s+(?:fever|temperature)\b|\bfever\s+of\s+(?:39|40|41|10[2-6])|"
                    r"\btemperature\s+(?:of\s+)?(?:39|40|41|10[2-6])", _I)
_STIFF_NECK = re.compile(r"\bstiff neck\b|\bneck\s+(?:is\s+)?(?:stiff|stiffness)\b|\bneck stiffness\b|"
                         r"\b(?:can'?t|cannot)\s+(?:bend|move)\s+(?:my|his|her)\s+neck\b", _I)
_TEXT_SPO2 = re.compile(r"\b(?:spo2|sp02|o2 sat(?:uration)?s?|oxygen(?: level| saturation| sats?)?)\D{0,12}(\d{2,3})\s*%?",
                        _I)
_TEXT_BP = re.compile(r"\b(?:bp|blood pressure)\D{0,12}(\d{2,3})\s*/\s*\d{2,3}", _I)


def _negated(text: str, start: int) -> bool:
    return bool(_NEG.search(text[max(0, start - 40):start]))


def _any(patterns: list[re.Pattern[str]], text: str) -> bool:
    for p in patterns:
        for m in p.finditer(text):
            if not _negated(text, m.start()):
                return True
    return False


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def detect_vitals(vitals: dict[str, Any] | list | None) -> list[str]:
    """SpO2 < 92 or SBP < 90 (keys: spo2/oxygen_saturation, sbp/systolic/systolic_bp/bp_systolic, bp='85/60')."""
    if not vitals:
        return []
    if isinstance(vitals, list):  # list of readings: use every one
        flags: list[str] = []
        for v in vitals:
            flags += [f for f in detect_vitals(v) if f not in flags]
        return flags
    if not isinstance(vitals, dict):
        return []
    low = {str(k).lower(): v for k, v in vitals.items()}
    flags = []
    spo2 = next((_num(low[k]) for k in ("spo2", "oxygen_saturation", "o2_sat", "sao2") if k in low), None)
    sbp = next((_num(low[k]) for k in ("sbp", "systolic", "systolic_bp", "bp_systolic") if k in low), None)
    if sbp is None and isinstance(low.get("bp"), str) and "/" in low["bp"]:
        sbp = _num(low["bp"].split("/")[0])
    if spo2 is not None and spo2 < SPO2_MIN:
        flags.append("low_spo2")
    if sbp is not None and sbp < SBP_MIN:
        flags.append("low_systolic_bp")
    return flags


def detect(text: str, vitals: dict[str, Any] | list | None = None) -> list[str]:
    text = text or ""
    found: list[str] = []
    for m in _CHEST.finditer(text):
        window = text[max(0, m.start() - 60): m.end() + 80]
        if not _negated(text, m.start()) and _CHEST_PLUS.search(window):
            found.append("chest_pain_plus")
            break
    for rule, patterns in _RULES.items():
        if _any(patterns, text):
            found.append(rule)
    if _FEVER.search(text) and _STIFF_NECK.search(text):
        found.append("fever_stiff_neck")
    for m in _TEXT_SPO2.finditer(text):
        v = _num(m.group(1))
        if v is not None and 50 <= v < SPO2_MIN:
            found.append("low_spo2")
            break
    for m in _TEXT_BP.finditer(text):
        v = _num(m.group(1))
        if v is not None and v < SBP_MIN:
            found.append("low_systolic_bp")
            break
    for f in detect_vitals(vitals):
        if f not in found:
            found.append(f)
    return found
