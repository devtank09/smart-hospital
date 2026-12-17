"""A2A host for the clinical_docs agent. Run: uvicorn app.main:create_app --factory"""

from __future__ import annotations

from typing import Any


def create_app() -> Any:
    from sh_agents.a2a import create_agent_app  # lazy: tests do not need the A2A/HTTP stack

    from app.agent import ClinicalDocsAgent

    return create_agent_app(ClinicalDocsAgent())
