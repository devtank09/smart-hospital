"""Test helpers shared by all services: signed test JWTs per role, fresh Postgres DBs, PII log asserts.

Environment: TEST_DATABASE_URL (default postgresql+asyncpg://postgres:postgres@localhost:55432/postgres).
"""

from __future__ import annotations

import os
import time
import uuid

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TEST_PRIVATE_PEM = _key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode()
TEST_PUBLIC_PEM = _key.public_key().public_bytes(serialization.Encoding.PEM,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo).decode()
ISSUER = "https://identity.smarthospital.local"
AUDIENCE = "smart-hospital"
BASE_DB_URL = os.environ.get("TEST_DATABASE_URL",
                             "postgresql+asyncpg://postgres:postgres@localhost:55432/postgres")


def make_token(role: str, sub: str | None = None, patient_id: str | None = None, staff_id: str | None = None,
               agent: str | None = None, expires_in: int = 1800, key: str | None = None) -> str:
    now = int(time.time())
    claims = {"sub": sub or str(uuid.uuid4()), "role": role, "iss": ISSUER, "aud": AUDIENCE, "iat": now,
              "exp": now + expires_in, "jti": uuid.uuid4().hex}
    if patient_id:
        claims["patient_id"] = str(patient_id)
    if staff_id:
        claims["staff_id"] = str(staff_id)
    if agent:
        claims["agent"] = agent
    return jwt.encode(claims, key or TEST_PRIVATE_PEM, algorithm="RS256", headers={"kid": "test"})


def auth(role: str, **kw) -> dict:
    return {"Authorization": f"Bearer {make_token(role, **kw)}"}


async def fresh_database(name: str) -> str:
    """Drop + create database ``name`` on the test server; returns its asyncpg URL."""
    import asyncpg

    raw = BASE_DB_URL.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(raw)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    base = BASE_DB_URL.rsplit("/", 1)[0]
    return f"{base}/{name}"


def test_env(service: str, db_url: str, **extra: str) -> dict[str, str]:
    env = {"SERVICE_NAME": service, "DATABASE_URL": db_url, "JWT_PUBLIC_KEY_PEM": TEST_PUBLIC_PEM,
           "JWT_ISSUER": ISSUER, "JWT_AUDIENCE": AUDIENCE, "SB_ENABLED": "false", "DB_AUTO_CREATE": "true",
           "PATIENT_REF_HMAC_KEY": "test-key", "ENVIRONMENT": "test"}
    env.update(extra)
    return env


def assert_no_pii(text: str, values: list[str]) -> None:
    """T9 / CI check: none of the synthetic PII values may appear in captured telemetry text."""
    leaked = [v for v in values if v and v in text]
    assert not leaked, f"PII leaked into telemetry: {leaked}"
