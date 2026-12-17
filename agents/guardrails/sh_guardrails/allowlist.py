"""Loader for tool_allowlist.yaml.

    allowed_tools(agent) -> set[str]        accepts "concierge", "agent-concierge", "agent_concierge"
    requires_confirmation(tool) -> bool
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PATH = Path(__file__).with_name("tool_allowlist.yaml")


@lru_cache(maxsize=1)
def _load() -> dict[str, Any]:
    return yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}


def _norm(agent: str) -> str:
    a = agent.strip().lower().replace("-", "_")
    return a[len("agent_"):] if a.startswith("agent_") else a


def allowed_tools(agent: str) -> set[str]:
    return set(_load().get("agents", {}).get(_norm(agent), []) or [])


def requires_confirmation(tool: str) -> bool:
    return tool in set(_load().get("requires_confirmation", []) or [])


def all_agents() -> list[str]:
    return list(_load().get("agents", {}))
