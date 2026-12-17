"""JWT validation and role / patient-scope enforcement (docs/06 §2, ADR-007).

Usage::

    @router.get("/v1/patients/{pid}")
    async def get_patient(pid: UUID, caller: Caller = Depends(require_role("patient", "doctor"))):
        caller.assert_patient_scope(pid)
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx
import jwt
from fastapi import Request

from sh_common.context import user_role_var
from sh_common.errors import AuthInvalid, Forbidden
from sh_common.telemetry import M

log = logging.getLogger(__name__)

ALL_ROLES = ("patient", "receptionist", "doctor", "nurse", "lab_technician", "pharmacist",
             "billing_officer", "admin", "sre", "system")
STAFF_ROLES = tuple(r for r in ALL_ROLES if r not in ("patient", "system", "sre"))


@dataclass
class Caller:
    sub: str
    role: str
    patient_id: str | None = None
    staff_id: str | None = None
    agent: str | None = None
    token: str = ""
    claims: dict = field(default_factory=dict)

    @property
    def actor_id(self) -> str:
        return self.sub

    @property
    def purpose(self) -> str:
        if self.role == "patient":
            return "self"
        if self.role == "system":
            return f"agent:{self.agent or 'system'}"
        if self.role == "billing_officer":
            return "billing"
        if self.role in ("admin", "sre"):
            return "operations"
        return "treatment"

    def is_patient_self(self, patient_id) -> bool:
        return self.role == "patient" and str(self.patient_id) == str(patient_id)

    def assert_patient_scope(self, patient_id) -> None:
        """Patients may only touch their own records; other roles are governed by require_role."""
        if self.role == "patient" and str(self.patient_id) != str(patient_id):
            _deny(self.role, "patient_scope")
            raise Forbidden("Access to another patient's record is not allowed")


class _KeyStore:
    def __init__(self) -> None:
        self.pem: str = ""
        self.jwks_url: str = ""
        self.issuer: str = ""
        self.audience: str = ""
        self._keys: dict[str, object] = {}
        self._fetched_at = 0.0

    async def key_for(self, kid: str | None):
        if self.pem:
            return self.pem
        if not self.jwks_url:
            raise AuthInvalid("Token validation not configured")
        if kid not in self._keys or time.time() - self._fetched_at > 600:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(self.jwks_url)
                r.raise_for_status()
                self._keys = {k["kid"]: jwt.PyJWK(k).key for k in r.json()["keys"]}
                self._fetched_at = time.time()
        if kid not in self._keys:
            raise AuthInvalid("Unknown signing key")
        return self._keys[kid]


KEYS = _KeyStore()
_service_name = "unknown-service"
DenyHook = Callable[[str, str, str], Awaitable[None]]
_deny_hook: DenyHook | None = None


def configure(service_name: str, issuer: str, audience: str, jwks_url: str = "", pem: str = "",
              deny_hook: DenyHook | None = None) -> None:
    global _service_name, _deny_hook
    _service_name = service_name
    KEYS.issuer, KEYS.audience, KEYS.jwks_url, KEYS.pem = issuer, audience, jwks_url, pem
    _deny_hook = deny_hook


def _deny(role: str, reason: str) -> None:
    M.auth_failures.add(1, {"reason": reason, "service": _service_name})
    log.warning("access.denied", extra={"reason": reason, "actor_role": role, "audit": True})


async def decode_token(token: str) -> dict:
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise AuthInvalid("Unsupported token algorithm")
        key = await KEYS.key_for(header.get("kid"))
        return jwt.decode(token, key, algorithms=["RS256"], audience=KEYS.audience, issuer=KEYS.issuer,
                          options={"require": ["exp", "sub", "iss", "aud"]})
    except AuthInvalid:
        raise
    except jwt.ExpiredSignatureError as e:
        raise AuthInvalid("Token expired") from e
    except (jwt.InvalidTokenError, ValueError, json.JSONDecodeError, httpx.HTTPError) as e:
        raise AuthInvalid("Invalid token") from e


def require_role(*roles: str):
    """FastAPI dependency: validate the bearer token and require one of ``roles`` (deny by default)."""
    for r in roles:
        if r not in ALL_ROLES:
            raise ValueError(f"unknown role {r}")

    async def dep(request: Request) -> Caller:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            _deny("anonymous", "missing_token")
            await _call_hook("anonymous", "missing_token", request)
            raise AuthInvalid("Missing bearer token")
        token = auth.split(" ", 1)[1].strip()
        try:
            claims = await decode_token(token)
        except AuthInvalid as e:
            _deny("anonymous", "invalid_token")
            await _call_hook("anonymous", "invalid_token", request)
            raise e
        caller = Caller(sub=str(claims["sub"]), role=claims.get("role", ""), patient_id=claims.get("patient_id"),
                        staff_id=claims.get("staff_id"), agent=claims.get("agent"), token=token, claims=claims)
        user_role_var.set(caller.role)
        if caller.role not in roles:
            _deny(caller.role, "role_forbidden")
            await _call_hook(caller.role, "role_forbidden", request, caller.sub)
            raise Forbidden(f"Role '{caller.role}' is not allowed for this operation")
        request.state.caller = caller
        return caller

    dep.__sh_roles__ = roles  # type: ignore[attr-defined]
    return dep


async def _call_hook(role: str, reason: str, request: Request, actor: str = "anonymous") -> None:
    if _deny_hook is None:
        return
    try:
        await _deny_hook(actor, role, f"{reason}:{request.method} {request.url.path}")
    except Exception:
        log.exception("audit.deny_hook_failed")


def public():
    """Explicit marker dependency for unauthenticated routes (deny-by-default test checks for it)."""

    async def dep() -> None:
        return None

    dep.__sh_public__ = True  # type: ignore[attr-defined]
    return dep


class SystemTokenProvider:
    """Client-credentials token for event-triggered calls (role=system)."""

    def __init__(self, identity_url: str, client_id: str, client_secret: str) -> None:
        self.identity_url, self.client_id, self.client_secret = identity_url.rstrip("/"), client_id, client_secret
        self._token: str | None = None
        self._exp = 0.0

    async def token(self) -> str:
        if self._token and time.time() < self._exp - 60:
            return self._token
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{self.identity_url}/v1/auth/token",
                             json={"client_id": self.client_id, "client_secret": self.client_secret})
            r.raise_for_status()
            body = r.json()
        self._token = body["access_token"]
        self._exp = time.time() + int(body.get("expires_in", 1800))
        return self._token


def new_jti() -> str:
    return uuid.uuid4().hex
