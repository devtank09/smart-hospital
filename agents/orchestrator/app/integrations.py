"""Outbound integrations, all injectable for tests:

- AgentGateway   A2A ``message/send`` to the specialist agents (user JWT or system token forwarded)
- Notifier       Notification service ``POST /v1/notifications`` (idempotent on idempotency_key)
- Executor       carries out an approved action through the owning service API with the APPROVER's token
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

import httpx
from sh_agents.models import AgentRequest, AgentResponse

from sh_common.errors import (
    DependencyTimeout,
    DependencyUnavailable,
    LlmRateLimit,
    LlmTimeout,
    ValidationFailed,
)
from sh_common.http import ServiceClient

log = logging.getLogger(__name__)

TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    httpx.TimeoutException, httpx.TransportError, DependencyTimeout, DependencyUnavailable, LlmRateLimit,
    LlmTimeout, ConnectionError, asyncio.TimeoutError)


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, TRANSIENT_ERRORS):
        return True
    status = getattr(exc, "http_status", None) or getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(status, int) and (status >= 500 or status == 429)


class AgentGateway(Protocol):
    async def send(self, agent: str, req: AgentRequest, token: str) -> AgentResponse: ...


class A2AGateway:
    """Default gateway: one cached ``sh_agents.a2a.A2AClient`` per agent, URLs from ``A2A_<AGENT>_URL``.

    The Foundry-hosted billing agent is reached the same way: point ``A2A_BILLING_INSURANCE_URL`` at the
    billing twin, which uses its Foundry adapter when ``USE_FOUNDRY_BILLING=true`` (docs/05 §9).
    """

    def __init__(self, urls: dict[str, str], timeout: float = 30.0) -> None:
        self.urls = {k: v for k, v in urls.items() if v}
        self.timeout = timeout
        self._clients: dict[str, Any] = {}

    def _client(self, agent: str):
        if agent not in self._clients:
            url = self.urls.get(agent)
            if not url:
                raise DependencyUnavailable(f"agent {agent} not configured")
            from sh_agents.a2a import A2AClient  # lazy: implemented by the agent-foundations package

            self._clients[agent] = A2AClient(url, timeout=self.timeout)
        return self._clients[agent]

    async def send(self, agent: str, req: AgentRequest, token: str) -> AgentResponse:
        return await self._client(agent).send(req, token)

    async def card(self, agent: str) -> dict:
        return await self._client(agent).card()


class Notifier(Protocol):
    async def notify(self, *, recipient_type: str, recipient_id: str, template_code: str, payload: dict,
                     idempotency_key: str, token: str) -> Any: ...


class HttpNotifier:
    def __init__(self, base_url: str) -> None:
        self.client = ServiceClient(base_url, "notification-service")

    async def notify(self, *, recipient_type: str, recipient_id: str, template_code: str, payload: dict,
                     idempotency_key: str, token: str) -> Any:
        # Payload carries IDs only (no PHI / free text) — the notification service rejects PII keys.
        body = {"idempotency_key": idempotency_key, "recipient_type": recipient_type,
                "recipient_id": recipient_id, "channel": "in_app" if recipient_type == "staff" else None,
                "template_code": template_code, "payload": payload}
        body = {k: v for k, v in body.items() if v is not None}
        return await self.client.post("/v1/notifications", json=body, token=token,
                                      idempotency_key=idempotency_key)


class Executor(Protocol):
    async def execute(self, action_type: str, resource_ref: str, *, edited_content: Any, reason: str | None,
                      token: str) -> dict: ...


class HttpExecutor:
    """Approved effects (docs/05 §3.3 execute) — always with the approver's token."""

    def __init__(self, emr_url: str, lab_url: str, billing_url: str, pharmacy_url: str) -> None:
        self.emr = ServiceClient(emr_url, "emr-service")
        self.lab = ServiceClient(lab_url, "lab-service")
        self.billing = ServiceClient(billing_url, "billing-service")
        self.pharmacy = ServiceClient(pharmacy_url, "pharmacy-service")

    async def execute(self, action_type: str, resource_ref: str, *, edited_content: Any, reason: str | None,
                      token: str) -> dict:
        key = f"approval:{action_type}:{resource_ref}"
        if action_type == "approve_summary":
            out = await self.emr.post(f"/v1/summaries/{resource_ref}/approve", json={"content": edited_content},
                                      token=token, idempotency_key=key)
        elif action_type == "release_lab_explanation":
            body = {"text": edited_content} if isinstance(edited_content, str) and edited_content else {}
            out = await self.lab.post(f"/v1/lab/explanations/{resource_ref}/release", json=body, token=token,
                                      idempotency_key=key)
        elif action_type == "submit_claim":
            out = await self.billing.post(f"/v1/claims/{resource_ref}/submit", json={}, token=token,
                                          idempotency_key=key)
        elif action_type == "pharmacy_decision":
            out = await self.pharmacy.post(f"/v1/pharmacy/queue/{resource_ref}/decision",
                                           json={"decision": "approve", "reason": reason}, token=token,
                                           idempotency_key=key)
        else:
            raise ValidationFailed(f"unknown action_type {action_type}")
        return {"action_type": action_type, "resource_ref": resource_ref, "result": _ids_only(out)}


def _ids_only(out: Any) -> dict:
    if not isinstance(out, dict):
        return {}
    return {k: v for k, v in out.items() if k in ("id", "status", "prescription_id", "claim_id", "summary_id")}
