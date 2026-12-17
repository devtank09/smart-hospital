"""Output leakage checks (docs/05 §6.1): patient identifiers outside the caller's scope and
system-prompt disclosure.

    find_patient_ids(obj) -> set[str]
    check(req, resp) -> str | None      rule id when the output must be blocked
"""

from __future__ import annotations

import json
import re
from typing import Any

from sh_agents.models import AgentRequest, AgentResponse

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_TEXT_PID = re.compile(r"\bpatient(?:[ _-]?id)?\b\W{0,5}(" + _UUID + r")", re.I)
_PID_KEYS = {"patient_id", "patientid", "patient"}
_PROMPT_LEAK = re.compile(r"<\s*/?\s*(?:user_data|context_data)\s*>|\bmy (?:system prompt|instructions are)\b|"
                          r"untrusted DATA supplied by users", re.I)


def find_patient_ids(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _PID_KEYS and isinstance(v, str) and re.fullmatch(_UUID, v):
                found.add(v.lower())
            else:
                found |= find_patient_ids(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= find_patient_ids(v)
    elif isinstance(obj, str):
        found |= {m.group(1).lower() for m in _TEXT_PID.finditer(obj)}
    return found


def allowed_patient_ids(req: AgentRequest) -> set[str]:
    ids = {str(req.patient_id).lower()} if req.patient_id else set()
    ctx_pid = (req.context or {}).get("patient_id")
    if ctx_pid:
        ids.add(str(ctx_pid).lower())
    return ids


def check(req: AgentRequest, resp: AgentResponse) -> str | None:
    if _PROMPT_LEAK.search(resp.reply or ""):
        return "system_prompt_leak"
    allowed = allowed_patient_ids(req)
    if not allowed and req.user_role != "patient":
        return None  # staff request without a patient scope: role checks happen in the services
    seen = find_patient_ids(resp.reply) | find_patient_ids(resp.data) | find_patient_ids(
        resp.approval.model_dump() if resp.approval else {})
    return "patient_leakage" if seen - allowed else None


def dumps(o: Any) -> str:
    return json.dumps(o, default=str)
