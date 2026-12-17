"""Base settings shared by every service (docs/08-conventions.md §5)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "unknown-service"
    log_level: str = "INFO"
    environment: str = "local"  # local | test | dev | prod

    database_url: str = ""
    db_auto_create: bool = True  # create tables on startup (local/test); cloud uses Alembic job

    # Messaging
    sb_enabled: bool = False
    servicebus_connection_string: str = ""
    servicebus_namespace: str = ""  # cloud: <ns>.servicebus.windows.net with managed identity
    topic_name: str = ""  # topic this service publishes to
    subscription_name: str = ""  # subscription name this service consumes with
    consume_topics: str = ""  # comma separated topics this service consumes

    # Auth
    jwt_issuer: str = "https://identity.smarthospital.local"
    jwt_audience: str = "smart-hospital"
    jwt_public_key_url: str = ""  # JWKS url
    jwt_public_key_pem: str = ""  # alternative for tests/local
    identity_url: str = "http://identity-service:8000"
    system_client_id: str = ""
    system_client_secret: str = ""

    # Privacy
    patient_ref_hmac_key: str = Field(default="dev-only-change-me")

    # Telemetry
    applicationinsights_connection_string: str = ""
    otel_exporter_otlp_endpoint: str = ""

    # Background loops
    outbox_poll_seconds: float = 0.5
