"""Shared guardrail helpers: telemetry for every check / block (docs/05 §6, docs/07 §4)."""

from __future__ import annotations

import logging

from sh_common.telemetry import M, tracer

log = logging.getLogger("sh_guardrails")

NEGATION_RE_SRC = r"\b(?:no|not|never|without|denies|deny|denied|isn't|wasn't|don't|doesn't|didn't|haven't|hasn't)\b"


def record(agent: str, rule: str, result: str) -> None:
    """Emit span ``guardrail.check`` (rule, result); blocks/escalations/rewrites also count
    ``sh.agent.guardrail_blocks{agent,rule}`` and write a log line (no content, ids only)."""
    with tracer.start_as_current_span("guardrail.check") as span:
        span.set_attribute("rule", rule)
        span.set_attribute("result", result)
        span.set_attribute("agent", agent)
    if result != "pass":
        M.agent_guardrail_blocks.add(1, {"agent": agent, "rule": rule})
        log.warning("guardrail.block", extra={"agent": agent, "rule": rule, "result": result, "audit": True})
