"""BaseAgent contract (docs/05 §7).

Subclasses set ``name`` and ``allowed_tools`` and implement ``handle(req, deps) -> AgentResponse``.
``run`` wraps it with: span ``agent.run``, metrics sh.agent.runs / sh.agent.duration_ms, input guardrails
(injection screening + red flags where ``check_red_flags``), output guardrails (diagnosis filter for
patient/nurse-facing output, leakage), tool allow-list enforcement, audit log line, error mapping.

Dependencies (LLM, tools, retriever) are injected through ``AgentDeps`` so tests run fully offline.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from sh_agents.models import AgentRequest, AgentResponse
from sh_common.telemetry import M, tracer

log = logging.getLogger(__name__)


@dataclass
class AgentDeps:
    llm: Any  # sh_agents.llm.LLM protocol
    tools: Any  # sh_agents.tools.ToolClient protocol (already bound to the caller's token)
    retriever: Any | None = None  # sh_agents.retrieval.Retriever protocol


class ToolNotAllowed(Exception):
    pass


class GuardedTools:
    """Wraps a ToolClient and enforces the agent's allow-list (docs/05 §4, tool_allowlist.yaml)."""

    def __init__(self, inner: Any, agent: str, allowed: set[str]) -> None:
        self.inner, self.agent, self.allowed = inner, agent, allowed

    async def call(self, tool: str, **args: Any) -> Any:
        if tool not in self.allowed:
            M.agent_guardrail_blocks.add(1, {"agent": self.agent, "rule": "tool_allowlist"})
            log.warning("guardrail.tool_blocked", extra={"agent": self.agent, "tool": tool})
            raise ToolNotAllowed(tool)
        return await self.inner.call(tool, **args)


class BaseAgent:
    name: str = "base"
    allowed_tools: set[str] = set()
    check_red_flags: bool = False  # triage + concierge (patient-facing)
    patient_facing: bool = False  # enables diagnosis-language output filter

    async def handle(self, req: AgentRequest, deps: AgentDeps) -> AgentResponse:  # pragma: no cover
        raise NotImplementedError

    async def run(self, req: AgentRequest, deps: AgentDeps) -> AgentResponse:
        from sh_guardrails import input_checks, output_checks  # implemented in agents/guardrails

        start = time.perf_counter()
        status = "ok"
        with tracer.start_as_current_span("agent.run") as span:
            span.set_attribute("agent", self.name)
            span.set_attribute("intent", req.intent or "")
            try:
                blocked = input_checks(self.name, req, red_flags=self.check_red_flags)
                if blocked is not None:
                    status = blocked.status
                    return blocked
                guarded = AgentDeps(llm=deps.llm, tools=GuardedTools(deps.tools, self.name, self.allowed_tools),
                                    retriever=deps.retriever)
                resp = await self.handle(req, guarded)
                resp = output_checks(self.name, req, resp, patient_facing=self.patient_facing)
                status = resp.status
                return resp
            except ToolNotAllowed as e:
                status = "blocked"
                return AgentResponse(agent=self.name, status="blocked", reply="This action is not permitted.",
                                     error_code="GUARDRAIL_BLOCKED", data={"tool": str(e)})
            except Exception as e:  # noqa: BLE001 — map to friendly error, never leak internals
                status = "failed"
                code = getattr(e, "code", "INTERNAL_ERROR")
                log.exception("agent.failed", extra={"agent": self.name, "error_code": code})
                return AgentResponse(agent=self.name, status="error", error_code=code,
                                     reply="The assistant is unavailable right now. Please try again or "
                                           "contact the hospital staff.")
            finally:
                run_status = {"blocked": "blocked", "escalated": "ok", "error": "failed", "failed": "failed"}.get(
                    status, "ok")
                M.agent_runs.add(1, {"agent": self.name, "status": run_status})
                M.agent_duration_ms.record((time.perf_counter() - start) * 1000, {"agent": self.name})
                span.set_attribute("status", status)
                log.info("agent.run", extra={"agent": self.name, "status": status, "intent": req.intent,
                                             "audit": True})
