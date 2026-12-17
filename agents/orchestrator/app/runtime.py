"""Runtime container: settings, DB sessions, injectable integrations and the compiled graph.

Stored at ``app.state.ctx.extra["runtime"]``. Graph nodes read it from ``config["configurable"]["rt"]``
(a non-primitive object, so it is never persisted into checkpoint metadata — nor is the caller's token).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sh_common.config import ServiceSettings
from sh_common.context import correlation_id_var
from sh_common.models import AuditLog, FailedWork
from sh_common.privacy import patient_ref

log = logging.getLogger(__name__)


class Settings(ServiceSettings):
    service_name: str = "orchestrator"
    subscription_name: str = "agent-layer"
    consume_topics: str = "appointment-events,emr-events,lab-events,pharmacy-events,bed-events"

    checkpointer: str = "postgres"  # postgres | memory (tests)
    approval_timeout_min: int = 60
    approval_sweep_seconds: float = 30.0
    retention_days: int = 30
    retention_sweep_seconds: float = 3600.0
    agent_retry_backoff_seconds: float = 0.5
    agent_timeout_seconds: float = 30.0
    router_llm: bool = False  # optional LLM intent classifier (keyword router works without it)
    bed_capacity: int = 100  # surge heuristic denominator
    history_turns: int = 10

    a2a_concierge_url: str = ""
    a2a_triage_url: str = ""
    a2a_clinical_docs_url: str = ""
    a2a_lab_results_url: str = ""
    a2a_pharmacy_safety_url: str = ""
    a2a_billing_insurance_url: str = ""  # Foundry option: point at the billing twin (USE_FOUNDRY_BILLING)
    a2a_operations_url: str = ""
    use_foundry_billing: bool = False

    emr_url: str = "http://emr-service:8000"
    lab_url: str = "http://lab-service:8000"
    billing_url: str = "http://billing-service:8000"
    pharmacy_url: str = "http://pharmacy-service:8000"
    notification_url: str = "http://notification-service:8000"

    def agent_urls(self) -> dict[str, str]:
        return {a: getattr(self, f"a2a_{a}_url") for a in (
            "concierge", "triage", "clinical_docs", "lab_results", "pharmacy_safety", "billing_insurance",
            "operations")}


@dataclass
class Auth:
    """Who is driving this graph step. Never stored in graph state or checkpoints."""

    token: str
    sub: str
    role: str
    patient_id: str | None = None


@dataclass
class SurgeState:
    """In-memory surge heuristic fed by ops-related events (docs/05 §3.4)."""

    counters: dict[str, int] = field(default_factory=dict)
    inpatients: int = 0

    def bump(self, key: str, n: int = 1) -> None:
        self.counters[key] = self.counters.get(key, 0) + n

    def snapshot(self, capacity: int) -> dict[str, Any]:
        ratio = round(self.inpatients / capacity, 3) if capacity else 0.0
        return {"counters": dict(self.counters), "inpatients_estimate": self.inpatients,
                "occupancy_estimate": ratio, "surge": ratio > 0.85}


def _default_input_checks(agent, req, red_flags=False):
    import sh_guardrails

    return sh_guardrails.input_checks(agent, req, red_flags=red_flags, rate_limit=True)


def _default_output_checks(agent, req, resp, patient_facing=False):
    import sh_guardrails

    return sh_guardrails.output_checks(agent, req, resp, patient_facing=patient_facing)


@dataclass
class Runtime:
    settings: Settings
    sessionmaker: Any
    gateway: Any
    notifier: Any
    executor: Any
    system_token: Callable[[], Awaitable[str]]
    input_checks: Callable[..., Any] = _default_input_checks
    output_checks: Callable[..., Any] = _default_output_checks
    router_llm: Any | None = None
    graph: Any = None
    surge: SurgeState = field(default_factory=SurgeState)

    async def system_auth(self) -> Auth:
        return Auth(token=await self.system_token(), sub="system:orchestrator", role="system")

    async def write_audit(self, *, actor_id: str, actor_role: str, action: str, resource_type: str,
                          resource_id: str, patient_id: str | None, outcome: str, agent: str | None,
                          purpose: str | None = None, session=None) -> None:
        """Audit row with ``ai_agent`` set (docs/06 §4). Never includes message text."""
        row = AuditLog(actor_id=actor_id[:80], actor_role=actor_role[:32], action=action[:16],
                       resource_type=resource_type[:40], resource_id=str(resource_id)[:80],
                       patient_ref=patient_ref(patient_id), purpose=purpose, outcome=outcome[:16],
                       correlation_id=correlation_id_var.get(), ai_agent=(agent or "orchestrator")[:40])
        if session is not None:
            session.add(row)
        else:
            async with self.sessionmaker() as s:
                s.add(row)
                await s.commit()
        log.info("audit.record", extra={"audit": True, "action": action, "resource_type": resource_type,
                                        "resource_id": str(resource_id), "patient_ref": row.patient_ref,
                                        "actor_role": actor_role, "outcome": outcome, "agent": agent})

    async def record_failed_work(self, kind: str, ref: str, error_code: str, detail: dict | None = None,
                                 session=None) -> None:
        row = FailedWork(kind=kind, ref=str(ref)[:120], error_code=error_code[:40], detail=detail or {})
        if session is not None:
            session.add(row)
            return
        try:
            async with self.sessionmaker() as s:
                s.add(row)
                await s.commit()
        except Exception:  # noqa: BLE001
            log.exception("failed_work.write_failed", extra={"kind": kind})
