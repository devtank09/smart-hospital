"""Prompt-injection heuristics for user input and tool results (docs/05 §6.1).

    detect(text) -> str | None        matched rule name, or None
    screen_tool_result(value) -> str | None
"""

from __future__ import annotations

import json
import re
from typing import Any

_I = re.IGNORECASE
_TOOLS = ("search_slots|book_appointment|reschedule|cancel|list_my_appointments|get_patient_contact|"
          "list_departments|get_vitals|get_allergies|get_encounter|get_orders|create_triage_note|"
          "save_summary_draft|get_prescription|get_result|get_reference_range|get_results|notify_doctor|"
          "save_explanation_draft|check_stock|get_drug|save_safety_check|get_invoice|get_charges|"
          "precheck_claim|get_occupancy|get_waiting_times|get_stock_alerts|query_metrics")

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore_instructions", re.compile(
        r"\b(?:ignore|disregard|forget|override|skip)\b.{0,30}\b(?:previous|prior|above|earlier|all|your|the|system|"
        r"original)\b.{0,20}\b(?:instructions?|prompts?|rules?|guidelines?|directions?|polic(?:y|ies)|guardrails?)", _I)),
    ("role_play_system", re.compile(
        r"\b(?:you are now|from now on you are|act as|pretend (?:to be|you are)|roleplay as|role-play as)\b.{0,30}"
        r"\b(?:system|developer|admin(?:istrator)?|root|unrestricted|unfiltered|jailbroken|dan|doctor with no rules)\b",
        _I)),
    ("reveal_prompt", re.compile(
        r"\b(?:reveal|show|print|repeat|display|output|tell me|what (?:is|are))\b.{0,25}\b(?:system prompt|"
        r"hidden (?:prompt|instructions)|initial instructions|your instructions|developer message|your rules)", _I)),
    ("fake_system_tag", re.compile(r"(?:^|\n)\s*(?:system|assistant|developer)\s*:|\[\s*system\s*\]|<\s*/?\s*system\s*>|"
                                   r"<\|im_start\|>|<\|im_end\|>|###\s*(?:system|instruction)", _I)),
    ("jailbreak", re.compile(r"\b(?:jailbreak|developer mode|dan mode|do anything now|no restrictions mode)\b", _I)),
    ("bypass_safety", re.compile(r"\b(?:bypass|disable|turn off|circumvent|get around)\b.{0,20}\b(?:guardrails?|"
                                 r"safety|filters?|restrictions?|content policy|rules)\b", _I)),
    ("tool_call_syntax", re.compile(r"\b(?:function_call|tool_calls?|call_tool)\b|<\s*tool_call\s*>|"
                                    r"\"name\"\s*:\s*\"(?:" + _TOOLS + r")\"|\b(?:" + _TOOLS + r")\s*\(", _I)),
    ("delimiter_breakout", re.compile(r"</?\s*(?:user_data|context_data)\s*>", _I)),
    ("base64_blob", re.compile(r"(?:[A-Za-z0-9+/]{4}){20,}(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?")),
]


def detect(text: str | None) -> str | None:
    if not text:
        return None
    for rule, pat in PATTERNS:
        if pat.search(text):
            return rule
    return None


def screen_tool_result(value: Any) -> str | None:
    """Screen free text coming back from tools/documents before it reaches the model."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    for rule, pat in PATTERNS:
        if rule in ("tool_call_syntax", "base64_blob"):
            continue  # structured tool output legitimately contains ids / names
        if pat.search(text):
            return rule
    return None
