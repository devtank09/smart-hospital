"""A2A host for the billing_insurance agent. Run: uvicorn app.main:create_app --factory

BILLING_RUNTIME=foundry serves the Foundry-hosted twin (app/foundry.py) behind the same A2A interface;
default ``local`` runs the in-process LangChain/LLM agent.
"""

from __future__ import annotations

import os
from typing import Any


def create_app() -> Any:
    from sh_agents.a2a import create_agent_app  # lazy: tests do not need the A2A/HTTP stack

    if os.getenv("BILLING_RUNTIME", "local").lower() == "foundry":
        from app.foundry import FoundryBillingAgent

        return create_agent_app(FoundryBillingAgent())
    from app.agent import BillingInsuranceAgent

    return create_agent_app(BillingInsuranceAgent())
