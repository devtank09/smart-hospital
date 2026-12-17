"""identity-service entrypoint. Run: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import db_models  # noqa: F401  (register tables)
from app.api import router, wellknown
from app.db_models import ServiceClient, User
from app.domain import PERSONAS, SigningKey, hash_secret, parse_system_clients
from sh_common import auth as auth_mod
from sh_common.app import ServiceContext, create_service_app
from sh_common.config import ServiceSettings
from sh_common.errors import ConfigError

log = logging.getLogger(__name__)
DEV_ENVS = ("local", "test")


class Settings(ServiceSettings):
    service_name: str = "identity-service"
    public_base_url: str = "http://identity-service:8000"
    jwt_signing_key_pem: str = ""
    token_ttl_seconds: int = 1800
    system_clients: str = ""  # "client_id:secret:agent;..."
    seed_demo_users: bool = False
    demo_password: str = ""
    demo_patient_id: str = ""
    demo_doctor_staff_id: str = ""


def load_signing_key(settings: Settings) -> SigningKey:
    if settings.jwt_signing_key_pem.strip():
        return SigningKey.from_pem(settings.jwt_signing_key_pem.replace("\\n", "\n").strip() + "\n")
    if settings.environment in DEV_ENVS:
        log.warning("identity.ephemeral_signing_key", extra={"reason": "JWT_SIGNING_KEY_PEM not set"})
        return SigningKey.generate()
    raise ConfigError("JWT_SIGNING_KEY_PEM is required outside local/test")


async def seed(ctx: ServiceContext) -> None:
    s_: Settings = ctx.settings  # type: ignore[assignment]
    async with ctx.db.sessionmaker() as s:
        for client_id, secret, agent in parse_system_clients(s_.system_clients):
            row = await s.get(ServiceClient, client_id)
            if row is None:
                s.add(ServiceClient(client_id=client_id, secret_hash=hash_secret(secret), agent=agent, scopes=[]))
            else:
                row.secret_hash, row.agent = hash_secret(secret), agent
        try:
            await s.commit()
        except IntegrityError:  # another replica seeded concurrently
            await s.rollback()

        if not s_.seed_demo_users:
            return
        password = s_.demo_password or ("Passw0rd!" if s_.environment in DEV_ENVS else "")
        if not password:
            log.warning("identity.seed_skipped", extra={"reason": "DEMO_PASSWORD not set"})
            return
        existing = set((await s.execute(select(User.username).where(User.username.in_(PERSONAS)))).scalars())
        pw_hash = hash_secret(password)
        created = 0
        for username, role in PERSONAS.items():
            if username in existing:
                continue
            s.add(User(username=username, password_hash=pw_hash, role=role,
                       patient_id=(s_.demo_patient_id or None) if role == "patient" else None,
                       staff_id=(s_.demo_doctor_staff_id or None) if role == "doctor" else None))
            created += 1
        try:
            await s.commit()
        except IntegrityError:
            await s.rollback()
        log.info("identity.seeded", extra={"count": created})


def create_app(settings: Settings | None = None):
    settings = settings or Settings()
    signer = load_signing_key(settings)
    app = create_service_app(settings, routers=[wellknown, router], on_startup=[seed])
    app.state.ctx.extra["signer"] = signer
    # Identity validates the tokens it issued itself with its own public key.
    auth_mod.KEYS.pem = signer.public_pem
    return app
