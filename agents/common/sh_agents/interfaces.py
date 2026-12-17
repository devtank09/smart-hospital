"""Protocols the specialist agents code against. Implementations: llm.py, tools.py, retrieval.py.
Fakes for tests live next to the implementations (FakeLLM, FakeToolClient, FakeRetriever).
"""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel

from sh_agents.models import Citation


class LLM(Protocol):
    async def structured(self, agent: str, system: str, user: str, schema: type[BaseModel],
                         data: dict[str, Any] | None = None) -> BaseModel:
        """Return an instance of ``schema``. ``user`` is wrapped as DATA (delimited), never merged into
        ``system``. ``data`` is extra JSON context (already minimised / masked)."""
        ...

    async def text(self, agent: str, system: str, user: str, data: dict[str, Any] | None = None) -> str:
        ...


class ToolClient(Protocol):
    async def call(self, tool: str, **args: Any) -> Any:
        """Call an MCP tool by name (server resolved from tool name), forwarding the caller's JWT."""
        ...


class Retriever(Protocol):
    async def search(self, agent: str, query: str, doc_types: list[str], k: int = 5,
                     audience: str | None = None) -> list[tuple[str, Citation]]:
        """Return [(passage_text, citation)]. Emits span rag.retrieve and sh.rag.empty_results."""
        ...
