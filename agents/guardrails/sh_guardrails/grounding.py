"""Grounding checks (docs/05 §6.1) for summaries, bill explanations and the ops brief.

    check_statements(statements, records_by_ref) -> list[dict]   unsupported statements
    check_figures(figures, invoice) -> list[dict]                figures that do not EXACTLY equal the invoice field
    check_ops_figures(figures, known_sources=None) -> list[dict] figures with a missing / unknown source
    flatten_ops_brief(brief) -> list[dict]                       all figures of {sections:[{figures:[...]}]}
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any


def _as_dict(x: Any) -> dict[str, Any]:
    if isinstance(x, Mapping):
        return dict(x)
    if hasattr(x, "model_dump"):
        return x.model_dump()
    return dict(getattr(x, "__dict__", {}))


def check_statements(statements: Iterable[Any], records_by_ref: Mapping[str, Any]) -> list[dict[str, Any]]:
    unsupported = []
    for s in statements or []:
        d = _as_dict(s)
        ref = d.get("source_ref")
        if not ref or str(ref) not in records_by_ref:
            unsupported.append(d)
    return unsupported


def _lookup(obj: Any, path: str) -> Any:
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, Mapping):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        elif isinstance(cur, list | tuple):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return _MISSING
        else:
            return _MISSING
    return cur


_MISSING = object()


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def check_figures(figures: Iterable[Any], invoice: Mapping[str, Any]) -> list[dict[str, Any]]:
    mismatches = []
    for f in figures or []:
        d = _as_dict(f)
        actual = _lookup(invoice, d.get("invoice_field", ""))
        if actual is _MISSING or actual is None:
            mismatches.append({**d, "reason": "unknown_field"})
            continue
        a, b = _dec(actual), _dec(d.get("value"))
        if a is None or b is None:
            if str(actual) != str(d.get("value")):
                mismatches.append({**d, "reason": "mismatch", "expected": actual})
        elif a != b:
            mismatches.append({**d, "reason": "mismatch", "expected": actual})
    return mismatches


def flatten_ops_brief(brief: Mapping[str, Any] | Any) -> list[dict[str, Any]]:
    b = _as_dict(brief)
    return [_as_dict(f) for s in b.get("sections", []) or [] for f in _as_dict(s).get("figures", []) or []]


def check_ops_figures(figures: Iterable[Any], known_sources: Iterable[str] | None = None) -> list[dict[str, Any]]:
    known = set(known_sources) if known_sources is not None else None
    missing = []
    for f in figures or []:
        d = _as_dict(f)
        src = d.get("source")
        if not src or (known is not None and src not in known):
            missing.append(d)
    return missing
