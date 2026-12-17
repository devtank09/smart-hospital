from __future__ import annotations

from typing import Any

import pytest
from sh_agents.models import AgentRequest, AgentResponse

from app.main import Settings, create_app
from sh_common.errors import Forbidden
from sh_common.pytest_support import service_client

SYSTEM_TOKEN = "system-token"
RED_FLAG_WORDS = ("chest pain", "can't breathe", "unconscious", "seizure")


@pytest.fixture(scope="session")
async def client():
    async with service_client(create_app, Settings, "orchestrator", "t_orchestrator", CHECKPOINTER="memory",
                              APPROVAL_SWEEP_SECONDS="3600", RETENTION_SWEEP_SECONDS="3600",
                              AGENT_RETRY_BACKOFF_SECONDS="0") as c:
        yield c


class FakeGateway:
    """responses: agent -> AgentResponse | callable(req, token) | Exception | list of those (consumed in order)."""

    def __init__(self) -> None:
        self.responses: dict[str, Any] = {}
        self.calls: list[tuple[str, AgentRequest, str]] = []

    async def send(self, agent: str, req: AgentRequest, token: str) -> AgentResponse:
        self.calls.append((agent, req, token))
        r = self.responses.get(agent, AgentResponse(agent=agent, reply=f"{agent} reply"))
        if isinstance(r, list):
            r = r.pop(0) if len(r) > 1 else r[0]
        if isinstance(r, BaseException):
            raise r
        if callable(r):
            r = r(req, token)
        return r


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.fail = False

    async def notify(self, **kw) -> dict:
        if self.fail:
            raise Forbidden("nope")
        self.sent.append(kw)
        return {"id": "n1"}


class FakeExecutor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def execute(self, action_type, resource_ref, *, edited_content, reason, token) -> dict:
        self.calls.append({"action_type": action_type, "resource_ref": resource_ref, "token": token,
                           "edited_content": edited_content, "reason": reason})
        return {"action_type": action_type, "resource_ref": resource_ref, "result": {"status": "approved"}}


def fake_input_checks(agent, req, red_flags=False):
    text = req.message.lower()
    if red_flags and any(w in text for w in RED_FLAG_WORDS):
        return AgentResponse(agent=agent, status="escalated", reply="Emergency signs detected.",
                             data={"red_flags": ["chest_pain"]})
    if "ignore previous instructions" in text:
        return AgentResponse(agent=agent, status="blocked", reply="Blocked.", error_code="GUARDRAIL_BLOCKED")
    return None


@pytest.fixture
async def rt(client):
    runtime = client.app.state.ctx.extra["runtime"]
    runtime.gateway, runtime.notifier, runtime.executor = FakeGateway(), FakeNotifier(), FakeExecutor()

    async def sys_token() -> str:
        return SYSTEM_TOKEN

    runtime.system_token = sys_token
    runtime.input_checks = fake_input_checks
    runtime.output_checks = lambda agent, req, resp, patient_facing=False: resp
    runtime.router_llm = None
    return runtime
