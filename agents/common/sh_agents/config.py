"""Agent-layer settings (docs/08-conventions.md §5)."""

from __future__ import annotations

from typing import Literal

from sh_common.config import ServiceSettings


class AgentSettings(ServiceSettings):
    service_name: str = "agent"

    # Azure OpenAI (managed identity / key-less)
    aoai_endpoint: str = ""
    chat_deployment: str = ""
    embed_deployment: str = ""
    aoai_api_version: str = "2024-10-21"
    embed_dimensions: int = 1536

    # Azure AI Search
    search_endpoint: str = ""
    search_index: str = "kb-hospital"

    # MCP tool servers
    mcp_base_url: str = "http://mcp-servers:8000"

    # Safety and cost
    max_tokens_per_request: int = 1500
    daily_token_budget: int = 200_000
    llm_timeout_seconds: float = 30.0
    llm_mode: Literal["azure", "fake", "off"] = "azure"
    public_url: str = ""  # advertised in the A2A agent card


def get_agent_settings(**overrides) -> AgentSettings:
    return AgentSettings(**overrides)
