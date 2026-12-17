"""PII minimisation before text reaches the LLM (docs/05 §6.1).

    mask_text(text, known_names=()) -> str     names/phones/emails/ids -> placeholders
    minimise(record, fields) -> dict            keep only the fields an agent needs
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_MRN = re.compile(r"\bMRN[-:\s]*\w+\b", re.I)
_INS = re.compile(r"\b(?:INS|POL|policy(?: number| no\.?)?|insurance(?: id| number| no\.?)?)[-:\s#]*[A-Z0-9-]{5,}\b", re.I)
_PHONE = re.compile(r"(?<![\w-])\+?\(?\d[\d\s().-]{7,}\d(?![\w-])")
_NAME_INTRO = re.compile(r"\b((?i:my name is|i am|i'm|this is|name:)\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})")
_TITLE_NAME = re.compile(r"\b((?:Mr|Mrs|Ms|Miss|Dr|Prof)\.?\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)")
_DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _phone(m: re.Match[str]) -> str:
    s = m.group(0)
    digits = sum(c.isdigit() for c in s)
    if digits < 9 or _DATE_LIKE.match(s.strip()):
        return s
    return "[PHONE]"


def mask_text(text: str | None, known_names: Iterable[str] = ()) -> str:
    if not text:
        return text or ""
    out = _EMAIL.sub("[EMAIL]", text)
    out = _UUID.sub("[ID]", out)
    out = _MRN.sub("[MRN]", out)
    out = _INS.sub("[INSURANCE_ID]", out)
    out = _PHONE.sub(_phone, out)
    out = _NAME_INTRO.sub(lambda m: m.group(1) + "[NAME]", out)
    out = _TITLE_NAME.sub(lambda m: m.group(1) + "[NAME]", out)
    for name in known_names:
        if name and len(name) > 1:
            out = re.sub(re.escape(name), "[NAME]", out, flags=re.I)
    return out


def minimise(record: dict[str, Any] | None, fields: Iterable[str]) -> dict[str, Any]:
    if not record:
        return {}
    keep = set(fields)
    return {k: v for k, v in record.items() if k in keep}
