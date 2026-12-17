"""Identity tests: login ok/fail/lockout, JWKS verification, client credentials, RBAC (T11)."""

import jwt
from sqlalchemy import select

from app.db_models import AccessAudit
from app.domain import SigningKey, parse_system_clients, register_failure
from app.main import Settings, load_signing_key
from sh_common.testing import AUDIENCE, ISSUER, auth
from tests.conftest import DEMO_PATIENT_ID

PW = "Passw0rd!"


async def _login(client, username, password=PW):
    return await client.post("/v1/auth/login", json={"username": username, "password": password})


def _verify_with_jwks(token: str, jwks: dict) -> dict:
    kid = jwt.get_unverified_header(token)["kid"]
    key = next(jwt.PyJWK(k).key for k in jwks["keys"] if k["kid"] == kid)
    return jwt.decode(token, key, algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER)


async def _audit_actions(client, user_id: str) -> list[str]:
    async with client.app.state.ctx.db.sessionmaker() as s:
        rows = (await s.execute(select(AccessAudit).where(AccessAudit.user_id == user_id)
                                .order_by(AccessAudit.id))).scalars().all()
    return [r.action for r in rows]


def test_domain_units():
    assert parse_system_clients("a:b:c; bad ;d:e:f") == [("a", "b", "c"), ("d", "e", "f")]
    k1, k2 = SigningKey.generate(), SigningKey.generate()
    assert k1.kid != k2.kid and SigningKey.from_pem(k1.private_pem).kid == k1.kid
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    assert register_failure(3, now) == (4, None)
    n, locked = register_failure(4, now)
    assert n == 0 and locked is not None and locked > now


def test_ephemeral_key_only_in_dev():
    import pytest

    from sh_common.errors import ConfigError

    assert load_signing_key(Settings(environment="test", database_url="x")).kid
    with pytest.raises(ConfigError):
        load_signing_key(Settings(environment="prod", database_url="x"))


async def test_login_success_and_jwks(client):
    r = await _login(client, "patient1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] == 1800 and body["role"] == "patient"
    jwks = (await client.get("/.well-known/jwks.json")).json()
    assert jwks["keys"][0]["alg"] == "RS256" and "d" not in jwks["keys"][0]
    claims = _verify_with_jwks(body["access_token"], jwks)
    assert claims["role"] == "patient" and claims["patient_id"] == DEMO_PATIENT_ID
    assert claims["exp"] - claims["iat"] == 1800 and claims["jti"]
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["sub"] == claims["sub"]
    actions = await _audit_actions(client, claims["sub"])
    assert "login.success" in actions and "token.issued" in actions

    r = await _login(client, "doctor1")
    assert jwt.decode(r.json()["access_token"], options={"verify_signature": False})["staff_id"] == "DOC-001"


async def test_openid_configuration(client):
    r = await client.get("/.well-known/openid-configuration")
    assert r.status_code == 200
    body = r.json()
    assert body["issuer"] == ISSUER
    assert body["jwks_uri"] == "https://apim.example.test/identity/.well-known/jwks.json"
    assert body["token_endpoint"] == "https://apim.example.test/identity/v1/auth/login"
    assert body["id_token_signing_alg_values_supported"] == ["RS256"]


async def test_login_failure_and_lockout(client):
    r = await client.post("/v1/users", json={"username": "lockme", "password": "Corr3ctHorse!", "role": "nurse"},
                          headers=auth("admin"))
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    assert "password_hash" not in r.json()
    r = await _login(client, "nobody", "whatever")
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_INVALID"
    for _ in range(5):
        r = await _login(client, "lockme", "wrong-password")
        assert r.status_code == 401
    # now locked even with the right password
    r = await _login(client, "lockme", "Corr3ctHorse!")
    assert r.status_code == 401 and "locked" in r.json()["error"]["message"].lower()
    actions = await _audit_actions(client, uid)
    assert actions.count("login.failure") == 6 and "login.success" not in actions


async def test_client_credentials(client):
    r = await client.post("/v1/auth/token", json={"client_id": "agent-lab", "client_secret": "s3cret-lab"})
    assert r.status_code == 200, r.text
    jwks = (await client.get("/.well-known/jwks.json")).json()
    claims = _verify_with_jwks(r.json()["access_token"], jwks)
    assert claims["role"] == "system" and claims["agent"] == "lab_results" and claims["sub"] == "agent-lab"
    r = await client.post("/v1/auth/token", json={"client_id": "agent-lab", "client_secret": "nope"})
    assert r.status_code == 401
    r = await client.post("/v1/auth/token", json={"client_id": "agent-lab", "client_secret": "x", "extra": 1})
    assert r.status_code == 422


async def test_rbac_and_admin(client):
    assert (await client.get("/v1/auth/me")).status_code == 401
    r = await client.get("/v1/roles", headers=auth("doctor"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    r = await client.get("/v1/roles", headers=auth("admin"))
    assert r.status_code == 200
    body = r.json()
    assert "lab_technician" in body["roles"] and body["permission_matrix"]["lab_technician"]["patient"] == "R minimal"
    r = await client.post("/v1/users", json={"username": "x1", "password": "Passw0rd!", "role": "nurse"},
                          headers=auth("receptionist"))
    assert r.status_code == 403
    r = await client.post("/v1/users", json={"username": "pat9", "password": "Passw0rd!", "role": "patient"},
                          headers=auth("admin"))
    assert r.status_code == 422
    r = await client.post("/v1/users", json={"username": "patient1", "password": "Passw0rd!", "role": "nurse"},
                          headers=auth("admin"))
    assert r.status_code == 409
    r = await client.post("/v1/audit/access-denied", json={"service": "lab-service", "reason": "role_forbidden"},
                          headers=auth("system", agent="x"))
    assert r.status_code == 202


async def test_health(client):
    assert (await client.get("/health")).json()["status"] == "ok"
    assert (await client.get("/ready")).status_code == 200


def test_every_route_declares_roles():
    from app.api import router, wellknown

    for route in [*router.routes, *wellknown.routes]:
        deps = [d.call for d in route.dependant.dependencies]
        assert any(getattr(d, "__sh_roles__", None) or getattr(d, "__sh_public__", False) for d in deps), route.path
