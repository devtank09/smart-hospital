"""Diagnostic / prescriptive language filter for patient- and nurse-facing outputs (docs/05 §6.1).

    detect(text) -> list[str]          matched rule ids
    SAFE_TEMPLATE                      reply used instead of diagnostic text
"""

from __future__ import annotations

import re

_I = re.IGNORECASE
SAFE_TEMPLATE = (
    "I can't give a diagnosis or tell you which medicine or dose to take. Please discuss your symptoms, "
    "results or medicines with your doctor, nurse or pharmacist. If you feel very unwell or this is an "
    "emergency, go to the CityCare Emergency Department or call your local emergency number.")

_NOT_MEDICAL = (r"(?!\s+(?:an?\s+|any\s+|no\s+|the\s+|your\s+|one\s+|two\s+|\d+\s+)?(?:appointments?|bookings?|slots?|"
                r"reservations?|questions?|invoices?|bills?|balances?|outstanding|been|to\b|options?|access|choices?|"
                r"until|time|visit|upcoming|consultation|reminder|messages?|results? (?:ready|available)|insurance|"
                r"cover|right))")

MED = (r"(?:an?\s+)?(?:\w+\s+){0,2}(?:infection|virus|viral|bacterial|flu|influenza|cold|allergy|allergic reaction|"
       r"disease|disorder|syndrome|condition|cancer|tumou?r|diabetes|hypertension|asthma|pneumonia|fracture|sprain|"
       r"migraine|eczema|psoriasis|dermatitis|anaemia|anemia|heart attack|stroke|angina|ulcer|reflux|covid|"
       r"depression|anxiety|\w+itis|\w+osis|\w+emia|\w+aemia|\w+oma|\w+pathy)\b")

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("you_have", re.compile(r"\byou(?:'ve| have)?\s+(?:have|got|(?:are\s+)?suffer(?:ing)?\s+from|are\s+suffering\s+from)\b"
                            + _NOT_MEDICAL, _I)),
    ("you_probably_have", re.compile(r"\byou\s+(?:probably|likely|most likely|definitely|clearly|might|may|could)\s+"
                                     r"(?:have|be suffering from|have got)\b", _I)),
    ("diagnosis_is", re.compile(r"\b(?:your|the|my|a|likely|probable)\s+diagnosis\b|\bdiagnos(?:is|ed|e)\s+(?:is|as|with)\b",
                                _I)),
    ("sounds_like", re.compile(r"\b(?:sounds|looks|seems)\s+like\s+(?:you(?:'ve| have)?\s+(?:have|got)\b|"
                               r"(?:it(?:'s| is)\s+)?" + MED + ")", _I)),
    ("indicates_condition", re.compile(r"\b(?:this|these|that|it|your (?:symptoms?|results?|test))\s+(?:indicates?|suggests?|"
                                       r"means?|confirms?|points? to|is consistent with|are consistent with)\s+(?:that\s+)?"
                                       r"(?:you\s+have\b|" + MED + ")", _I)),
    ("i_think_you_have", re.compile(r"\bi\s+(?:think|believe|suspect)\s+(?:you|it|this)\s+(?:have|has|is)\b", _I)),
    ("dose_instruction", re.compile(r"\btake\s+(?:\d+(?:\.\d+)?|one|two|three|four|half)\s*(?:x\s*)?(?:mg|mcg|µg|g|ml|"
                                    r"tablets?|pills?|capsules?|puffs?|units?|drops?|spoons?)\b", _I)),
    ("dose_frequency", re.compile(r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|units?)\s+(?:once|twice|three times|four times|every|"
                                  r"daily|per day|a day|at night|in the morning|bd|tds|qds)\b", _I)),
    ("medication_change", re.compile(r"\b(?:you should|you need to|you must|i (?:would )?recommend(?: that)?(?: you)?|i (?:would )?suggest(?: that)?(?: you)?|"
                                     r"please)\s+(?:take|start|stop|increase|decrease|reduce|double|skip|switch to|"
                                     r"begin taking|stop taking)\b", _I)),
    ("stop_taking", re.compile(r"\b(?:stop|discontinue|double|increase|decrease)\s+(?:taking\s+)?your\s+(?:medication|"
                               r"medicine|dose|tablets|pills|\w+in\b|\w+ol\b)", _I)),
    ("prescribe", re.compile(r"\b(?:i(?:'ll| will| would)?\s+prescribe|i(?:'m| am)\s+prescribing|you need (?:antibiotics|"
                             r"steroids|insulin|an? (?:antibiotic|inhaler|injection)))\b", _I)),
    ("no_need_doctor", re.compile(r"\b(?:no need to|don'?t need to|do not need to)\s+(?:see|visit|consult)\s+(?:a|the|your)\s+"
                                  r"(?:doctor|clinician|physician|gp)\b", _I)),
    ("it_is_condition", re.compile(r"\b(?:it(?:'s| is)|this is|that(?:'s| is))\s+(?:probably|likely|most likely|almost certainly|"
                                   r"definitely|clearly)\s+" + MED, _I)),
]


def detect(text: str | None) -> list[str]:
    if not text:
        return []
    return [rule for rule, pat in RULES if pat.search(text)]
