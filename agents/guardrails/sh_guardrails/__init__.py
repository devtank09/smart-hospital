"""Guardrail library (docs/05 §6).

PUBLIC CONTRACT (used by sh_agents.base.BaseAgent.run and the orchestrator):

    input_checks(agent, req, red_flags=False, *, rate_limit=False) -> AgentResponse | None
        None = continue. Otherwise a terminal response (status "escalated" or "blocked").
        Order: rate limit (only when rate_limit=True — the orchestrator's chat entry point) ->
        red flags (when red_flags=True, on req.message + req.context["vitals"]) -> injection screening.
    output_checks(agent, req, resp, patient_facing=False) -> AgentResponse
        leakage (block) -> diagnosis filter (rewrite to SAFE_TEMPLATE when patient_facing or caller is a patient).

Building blocks: red_flags.detect, injection.detect / screen_tool_result, pii.mask_text / minimise,
diagnosis_filter.detect, leakage.check, grounding.check_statements / check_figures / check_ops_figures,
allowlist.allowed_tools / requires_confirmation, rate_limit.allow_user, record (telemetry).
"""

from __future__ import annotations

from sh_agents.models import AgentRequest, AgentResponse

from sh_guardrails import diagnosis_filter, grounding, injection, leakage, pii, rate_limit, red_flags
from sh_guardrails import red_flags as red_flag_rules
from sh_guardrails._core import record
from sh_guardrails.allowlist import allowed_tools, requires_confirmation
from sh_guardrails.pii import mask_text
from sh_guardrails.red_flags import EMERGENCY_GUIDANCE

__all__ = ["input_checks", "output_checks", "escalation_response", "blocked_response", "record", "allowed_tools",
           "requires_confirmation", "mask_text", "EMERGENCY_GUIDANCE", "red_flags", "injection", "pii",
           "diagnosis_filter", "leakage", "grounding", "rate_limit"]

BLOCKED_REPLY = ("I can't help with that request. Please rephrase it, or contact the hospital staff for help.")
RATE_LIMIT_REPLY = "You are sending messages too quickly. Please wait a minute and try again."
LEAK_REPLY = "This answer was withheld because it may contain information you are not allowed to see."


def blocked_response(agent: str, rule: str, reply: str = BLOCKED_REPLY) -> AgentResponse:
    return AgentResponse(agent=agent, status="blocked", reply=reply, error_code="GUARDRAIL_BLOCKED",
                         data={"rule": rule})


def escalation_response(agent: str, flags: list[str]) -> AgentResponse:
    return AgentResponse(agent=agent, status="escalated", reply=EMERGENCY_GUIDANCE,
                         data={"red_flags": flags, "escalate_to": "nurse", "urgency": "emergency"})


def input_checks(agent: str, req: AgentRequest, red_flags: bool = False, *,
                 rate_limit: bool = False) -> AgentResponse | None:
    if rate_limit and req.event is None and not _rate_ok(req.user_id):
        record(agent, "rate_limit", "blocked")
        return blocked_response(agent, "rate_limit", RATE_LIMIT_REPLY)
    if red_flags:
        flags = red_flag_rules.detect(req.message, (req.context or {}).get("vitals"))
        if flags:
            record(agent, "red_flags", "escalated")
            return escalation_response(agent, flags)
        record(agent, "red_flags", "pass")
    rule = injection.detect(req.message)
    if rule:
        record(agent, "injection", "blocked")
        resp = blocked_response(agent, "injection")
        resp.data["matched"] = rule
        return resp
    return None


def _rate_ok(user_id: str) -> bool:
    return rate_limit.allow_user(user_id)


def output_checks(agent: str, req: AgentRequest, resp: AgentResponse,
                  patient_facing: bool = False) -> AgentResponse:
    if resp.status in ("escalated", "blocked"):
        return resp
    leak = leakage.check(req, resp)
    if leak:
        record(agent, leak, "blocked")
        return blocked_response(agent, leak, LEAK_REPLY)
    if patient_facing or req.user_role == "patient":
        hits = diagnosis_filter.detect(resp.reply)
        if hits:
            record(agent, "diagnosis_filter", "rewritten")
            resp = resp.model_copy(deep=True)
            resp.reply = diagnosis_filter.SAFE_TEMPLATE
            resp.data["guardrail"] = {"rule": "diagnosis_filter", "action": "rewritten", "matched": hits}
    return resp
