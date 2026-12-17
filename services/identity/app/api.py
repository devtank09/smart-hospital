"""Identity REST API v1 (docs/03 §1, ADR-007)."""

from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import AccessAudit, ServiceClient, User
from app.domain import PERMISSION_MATRIX, hash_secret, is_locked, register_failure, verify_secret
from sh_common.app import SessionDep
from sh_common.auth import ALL_ROLES, Caller, public, require_role
from sh_common.db import utcnow
from sh_common.errors import AuthInvalid, Conflict, ValidationFailed
from sh_common.telemetry import M

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["identity"])
wellknown = APIRouter(prefix="/.well-known", tags=["identity"])
ANY = require_role(*ALL_ROLES)
SERVICE = "identity-service"
USER_ROLES = tuple(r for r in ALL_ROLES if r != "system")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(_In):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class ClientCredentialsIn(_In):
    client_id: str = Field(min_length=1, max_length=80)
    client_secret: str = Field(min_length=1, max_length=256)
    grant_type: str | None = Field(default=None, pattern="^client_credentials$")


class UserIn(_In):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.\-]+$")
    password: str = Field(min_length=8, max_length=256)
    role: str
    patient_id: uuid.UUID | None = None
    staff_id: str | None = Field(default=None, max_length=64)


class AccessDeniedIn(_In):
    service: str = Field(max_length=60)
    actor_id: str | None = Field(default=None, max_length=80)
    role: str | None = Field(default=None, max_length=32)
    reason: str = Field(max_length=80)
    source_ip: str | None = Field(default=None, max_length=64)


def _ip(request: Request) -> str | None:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return request.client.host if request.client else None


def _signer(request: Request):
    return request.app.state.ctx.extra["signer"]


def _fail(reason: str) -> None:
    M.auth_failures.add(1, {"reason": reason, "service": SERVICE})
    log.warning("auth.failure", extra={"reason": reason, "audit": True})


def _token_response(token: str, claims: dict, ttl: int) -> dict:
    return {"access_token": token, "token_type": "Bearer", "expires_in": ttl, "role": claims["role"],
            "patient_id": claims.get("patient_id"), "staff_id": claims.get("staff_id")}


@wellknown.get("/jwks.json", dependencies=[Depends(public())])
async def jwks(request: Request):
    return _signer(request).jwks()


@wellknown.get("/openid-configuration", dependencies=[Depends(public())])
async def openid_configuration(request: Request):
    st = request.app.state.ctx.settings
    base = st.public_base_url.rstrip("/")
    return {"issuer": st.jwt_issuer, "jwks_uri": f"{base}/.well-known/jwks.json",
            "id_token_signing_alg_values_supported": ["RS256"], "token_endpoint": f"{base}/v1/auth/login"}


@router.post("/auth/login", dependencies=[Depends(public())])
async def login(body: LoginIn, request: Request, s: AsyncSession = Depends(SessionDep)):
    st = request.app.state.ctx.settings
    ip = _ip(request)
    now = utcnow()
    user = (await s.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if user is not None and is_locked(user.locked_until, now):
        _fail("locked")
        s.add(AccessAudit(user_id=str(user.id), role=user.role, action="login.failure", source_ip=ip,
                          reason="locked"))
        await s.commit()
        raise AuthInvalid("Account temporarily locked. Try again later.")
    ok = await asyncio.to_thread(verify_secret, user.password_hash if user else None, body.password)
    if user is None or not ok or not user.is_active:
        reason = "bad_credentials" if user is None or not ok else "inactive"
        _fail(reason)
        if user is not None and not ok:
            user.failed_attempts, locked = register_failure(user.failed_attempts, now)
            if locked:
                user.locked_until = locked
                reason = "locked_out"
        s.add(AccessAudit(user_id=str(user.id) if user else None, role=user.role if user else None,
                          action="login.failure", source_ip=ip, reason=reason))
        await s.commit()
        raise AuthInvalid("Invalid username or password")
    user.failed_attempts, user.locked_until = 0, None
    ttl = st.token_ttl_seconds
    token, claims = _signer(request).mint(sub=str(user.id), role=user.role, issuer=st.jwt_issuer,
                                          audience=st.jwt_audience, ttl=ttl, patient_id=user.patient_id,
                                          staff_id=user.staff_id)
    s.add(AccessAudit(user_id=str(user.id), role=user.role, action="login.success", source_ip=ip))
    s.add(AccessAudit(user_id=str(user.id), role=user.role, action="token.issued", source_ip=ip,
                      reason=f"jti:{claims['jti']}"[:80]))
    await s.commit()
    log.info("auth.login", extra={"result": "success", "user_role": user.role, "resource_id": str(user.id)})
    return _token_response(token, claims, ttl)


@router.post("/auth/token", dependencies=[Depends(public())])
async def client_token(body: ClientCredentialsIn, request: Request, s: AsyncSession = Depends(SessionDep)):
    st = request.app.state.ctx.settings
    ip = _ip(request)
    client = await s.get(ServiceClient, body.client_id)
    ok = await asyncio.to_thread(verify_secret, client.secret_hash if client else None, body.client_secret)
    if client is None or not ok:
        _fail("bad_client_credentials")
        s.add(AccessAudit(user_id=body.client_id[:80], role="system", action="login.failure", source_ip=ip,
                          reason="bad_client_credentials"))
        await s.commit()
        raise AuthInvalid("Invalid client credentials")
    ttl = st.token_ttl_seconds
    token, claims = _signer(request).mint(sub=client.client_id, role="system", issuer=st.jwt_issuer,
                                          audience=st.jwt_audience, ttl=ttl, agent=client.agent)
    s.add(AccessAudit(user_id=client.client_id, role="system", action="token.issued", source_ip=ip,
                      reason=f"jti:{claims['jti']}"[:80]))
    await s.commit()
    return _token_response(token, claims, ttl) | {"agent": client.agent}


@router.get("/auth/me")
async def me(caller: Caller = Depends(ANY)):
    keys = ("sub", "role", "patient_id", "staff_id", "agent", "iss", "aud", "iat", "exp", "jti")
    return {k: caller.claims.get(k) for k in keys}


@router.get("/roles")
async def roles(caller: Caller = Depends(require_role("admin"))):
    return {"roles": list(ALL_ROLES), "permission_matrix": PERMISSION_MATRIX}


@router.post("/users", status_code=201)
async def create_user(body: UserIn, request: Request, caller: Caller = Depends(require_role("admin")),
                      s: AsyncSession = Depends(SessionDep)):
    if body.role not in USER_ROLES:
        raise ValidationFailed("Unknown role", details=[{"field": "role", "issue": "unknown role"}])
    if body.role == "patient" and body.patient_id is None:
        raise ValidationFailed("patient_id is required for role patient",
                               details=[{"field": "patient_id", "issue": "required for role patient"}])
    if (await s.execute(select(User.id).where(User.username == body.username))).first():
        raise Conflict("Username already exists")
    pw_hash = await asyncio.to_thread(hash_secret, body.password)
    u = User(username=body.username, password_hash=pw_hash, role=body.role,
             patient_id=str(body.patient_id) if body.patient_id else None, staff_id=body.staff_id)
    s.add(u)
    await s.flush()
    s.add(AccessAudit(user_id=caller.actor_id[:80], role=caller.role, action="user.created", source_ip=_ip(request),
                      reason=f"user:{u.id}"[:80]))
    await s.commit()
    return {"id": str(u.id), "username": u.username, "role": u.role, "patient_id": u.patient_id,
            "staff_id": u.staff_id, "is_active": u.is_active}


@router.post("/audit/access-denied", status_code=202)
async def access_denied(body: AccessDeniedIn, caller: Caller = Depends(require_role("system")),
                        s: AsyncSession = Depends(SessionDep)):
    s.add(AccessAudit(user_id=body.actor_id, role=body.role, action="access.denied", source_ip=body.source_ip,
                      reason=f"{body.service}:{body.reason}"[:80]))
    await s.commit()
    return {"status": "recorded"}
