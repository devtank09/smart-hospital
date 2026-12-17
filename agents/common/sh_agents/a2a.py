"""A2A hosting + client (docs/05 §9).

    create_agent_app(agent: BaseAgent, settings: AgentSettings | None = None, deps_factory=None) -> FastAPI
        - GET /health, GET /ready
        - GET /.well-known/agent.json  (A2A agent card: name, description, url, skills, auth bearer)
        - POST /a2a  JSON-RPC 2.0 "message/send": params.message.parts[0] = {"kind":"data","data": AgentRequest}
          Authorization header = caller's (user or system) JWT, validated with sh_common.auth (any role);
          builds AgentDeps(llm=get_llm(), tools=McpToolClient(token), retriever=get_retriever())
          (or ``deps_factory(token) -> AgentDeps`` when given — tests pass fakes)
          and returns result = {"kind":"message","role":"agent","parts":[{"kind":"data","data": AgentResponse}]}
          trace context continues from the incoming traceparent header.
          JSON-RPC errors: -32700 parse, -32600 invalid request, -32601 method not found, -32602 invalid params.

    class A2AClient:
        def __init__(self, base_url: str, timeout: float = 30.0, transport=None) -> None
        async def card(self) -> dict
        async def send(self, req: AgentRequest, token: str) -> AgentResponse

    Helpers: build_message_send(req, request_id) -> dict ; agent_card(agent, settings) -> dict
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry import propagate
from pydantic import ValidationError

from sh_agents.base import AgentDeps, BaseAgent
from sh_agents.config import AgentSettings
from sh_agents.models import AgentRequest, AgentResponse
from sh_common import auth as auth_mod
from sh_common import privacy
from sh_common.auth import ALL_ROLES, Caller, require_role
from sh_common.context import get_correlation_id
from sh_common.errors import (
    AppError,
    AuthInvalid,
    ConfigError,
    DependencyTimeout,
    DependencyUnavailable,
    Forbidden,
    install_error_handlers,
)
from sh_common.logging import setup_logging
from sh_common.middleware import CorrelationIdMiddleware
from sh_common.telemetry import setup_telemetry, tracer

log = logging.getLogger(__name__)

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
DepsFactory = Callable[[str], AgentDeps]


def _rpc_error(rid: Any, code: int, message: str, data: dict | None = None) -> JSONResponse:
    err: dict[str, Any] = {"code": code, "message": message}
    if data:
        err["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": err})


def agent_card(agent: BaseAgent, settings: AgentSettings) -> dict:
    desc = getattr(agent, "description", "") or (type(agent).__doc__ or "").strip().split("\n")[0]
    skills = getattr(agent, "skills", None) or [{
        "id": agent.name, "name": agent.name, "description": desc,
        "tags": ["smart-hospital"], "inputModes": ["data"], "outputModes": ["data"]}]
    return {
        "name": agent.name,
        "description": desc,
        "url": (settings.public_url.rstrip("/") + "/a2a") if settings.public_url else "/a2a",
        "version": "1.0",
        "protocolVersion": "0.2",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["data"],
        "defaultOutputModes": ["data"],
        "skills": skills,
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}},
        "security": [{"bearer": []}],
    }


def _default_deps_factory(settings: AgentSettings) -> DepsFactory:
    from sh_agents.llm import DisabledLLM, get_llm
    from sh_agents.retrieval import get_retriever
    from sh_agents.tools import McpToolClient

    try:
        llm = get_llm(settings)
    except ConfigError:
        log.warning("agent.llm_not_configured", extra={"error_code": "CONFIG_ERROR"})
        llm = DisabledLLM()
    retriever = get_retriever(settings)

    def factory(token: str) -> AgentDeps:
        return AgentDeps(llm=llm, tools=McpToolClient(token, settings.mcp_base_url), retriever=retriever)

    return factory


def create_agent_app(agent: BaseAgent, settings: AgentSettings | None = None,
                     deps_factory: DepsFactory | None = None) -> FastAPI:
    settings = settings or AgentSettings()
    setup_logging(settings.service_name, settings.log_level)
    privacy.configure(settings.patient_ref_hmac_key)
    auth_mod.configure(settings.service_name, settings.jwt_issuer, settings.jwt_audience,
                       settings.jwt_public_key_url, settings.jwt_public_key_pem)
    state: dict[str, Any] = {"factory": deps_factory}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_telemetry(settings.service_name, app)
        yield

    app = FastAPI(title=settings.service_name, version="1.0", lifespan=lifespan)
    app.add_middleware(CorrelationIdMiddleware)
    install_error_handlers(app)
    app.state.agent = agent
    app.state.settings = settings

    def _factory() -> DepsFactory:
        if state["factory"] is None:
            state["factory"] = _default_deps_factory(settings)
        return state["factory"]

    @app.get("/health", tags=["health"])
    async def health():
        return {"status": "ok", "service": settings.service_name}

    @app.get("/ready", tags=["health"])
    async def ready():
        checks = {"llm": settings.llm_mode if (settings.llm_mode != "azure" or settings.aoai_endpoint)
                  else "not_configured",
                  "search": "configured" if settings.search_endpoint else "disabled"}
        return {"status": "ready", "checks": checks}

    @app.get("/.well-known/agent.json", tags=["a2a"], dependencies=[Depends(auth_mod.public())])
    async def card():
        return agent_card(agent, settings)

    @app.post("/a2a", tags=["a2a"])
    async def a2a(request: Request, caller: Caller = Depends(require_role(*ALL_ROLES))):
        try:
            body = json.loads(await request.body() or b"null")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _rpc_error(None, PARSE_ERROR, "Parse error")
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
            return _rpc_error(body.get("id") if isinstance(body, dict) else None, INVALID_REQUEST,
                              "Invalid Request")
        rid = body.get("id")
        if body["method"] != "message/send":
            return _rpc_error(rid, METHOD_NOT_FOUND, "Method not found")
        try:
            part = body["params"]["message"]["parts"][0]
            if part.get("kind", "data") != "data":
                raise ValueError("data part required")
            req = AgentRequest.model_validate(part["data"])
        except (KeyError, IndexError, TypeError, ValueError, ValidationError):
            return _rpc_error(rid, INVALID_PARAMS, "Invalid params: expected a data part with an AgentRequest")

        # Identity comes from the validated token, not from the payload.
        if caller.role == "patient":
            req.patient_id = caller.patient_id
            req.user_role, req.user_id = "patient", caller.sub
        else:
            req.user_role = req.user_role or caller.role
            req.user_id = req.user_id or caller.sub
        req.correlation_id = req.correlation_id or get_correlation_id()

        ctx = propagate.extract(dict(request.headers))
        with tracer.start_as_current_span("a2a.message_send", context=ctx) as span:
            span.set_attribute("agent", agent.name)
            deps = _factory()(caller.token)
            resp = await agent.run(req, deps)
        msg = {"kind": "message", "role": "agent", "messageId": uuid.uuid4().hex,
               "parts": [{"kind": "data", "data": resp.model_dump(mode="json")}]}
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": msg})

    return app


def build_message_send(req: AgentRequest, request_id: str | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": request_id or uuid.uuid4().hex, "method": "message/send",
            "params": {"message": {"kind": "message", "role": "user", "messageId": uuid.uuid4().hex,
                                   "parts": [{"kind": "data", "data": req.model_dump(mode="json")}]}}}


class A2AClient:
    """Minimal A2A JSON-RPC client used by the orchestrator. ``transport`` is injectable for tests
    (e.g. ``httpx.ASGITransport(app=agent_app)``)."""

    def __init__(self, base_url: str, timeout: float = 30.0, transport: httpx.AsyncBaseTransport | None = None
                 ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.transport = transport
        self._card: dict | None = None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout, transport=self.transport)

    async def card(self) -> dict:
        if self._card is None:
            async with self._client() as c:
                r = await c.get("/.well-known/agent.json")
                r.raise_for_status()
                self._card = r.json()
        return self._card

    async def send(self, req: AgentRequest, token: str) -> AgentResponse:
        headers = {"Authorization": f"Bearer {token}", "x-correlation-id": req.correlation_id or
                   get_correlation_id(), "content-type": "application/json"}
        propagate.inject(headers)
        try:
            async with self._client() as c:
                r = await c.post("/a2a", content=json.dumps(build_message_send(req)), headers=headers)
        except httpx.TimeoutException as e:
            raise DependencyTimeout("Agent timed out") from e
        except httpx.TransportError as e:
            raise DependencyUnavailable("Agent unavailable") from e
        if r.status_code in (401, 403):
            cls = AuthInvalid if r.status_code == 401 else Forbidden
            raise cls(_err_message(r) or "Agent call not authorised")
        if r.status_code >= 500:
            raise DependencyUnavailable(f"Agent returned {r.status_code}")
        if r.status_code >= 400:
            raise AppError(_err_message(r) or "Agent call failed", http_status=r.status_code)
        body = r.json()
        if "error" in body:
            err = body["error"] or {}
            raise AppError(f"A2A error {err.get('code')}: {err.get('message')}", code="VALIDATION_ERROR"
                           if err.get("code") in (INVALID_PARAMS, INVALID_REQUEST) else "DEP_UNAVAILABLE",
                           http_status=502)
        try:
            data = body["result"]["parts"][0]["data"]
        except (KeyError, IndexError, TypeError) as e:
            raise DependencyUnavailable("Malformed agent response") from e
        return AgentResponse.model_validate(data)


def _err_message(r: httpx.Response) -> str:
    try:
        return r.json().get("error", {}).get("message", "")
    except Exception:
        return ""
