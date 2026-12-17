"""Offline fakes for tests and evaluation (no Azure needed)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from sh_agents.models import Citation


class FakeLLM:
    """Scripted LLM. ``structured_responses`` maps schema class name -> instance | dict | callable(user, data).
    ``text_response`` is a str or callable(user, data). Records every call in ``calls``."""

    def __init__(self, structured_responses: dict[str, Any] | None = None,
                 text_response: str | Callable[..., str] = "OK") -> None:
        self.structured_responses = structured_responses or {}
        self.text_response = text_response
        self.calls: list[dict[str, Any]] = []

    async def structured(self, agent: str, system: str, user: str, schema: type[BaseModel],
                         data: dict[str, Any] | None = None) -> BaseModel:
        self.calls.append({"kind": "structured", "agent": agent, "schema": schema.__name__, "user": user,
                           "data": data})
        r = self.structured_responses.get(schema.__name__)
        if r is None:
            raise KeyError(f"FakeLLM has no response for {schema.__name__}")
        if callable(r) and not isinstance(r, BaseModel):
            r = r(user, data)
        return r if isinstance(r, schema) else schema.model_validate(r)

    async def text(self, agent: str, system: str, user: str, data: dict[str, Any] | None = None) -> str:
        self.calls.append({"kind": "text", "agent": agent, "user": user, "data": data})
        return self.text_response(user, data) if callable(self.text_response) else self.text_response


class FakeToolClient:
    """``handlers`` maps tool name -> return value | callable(**args) (sync or async). Records ``calls``."""

    def __init__(self, handlers: dict[str, Any] | None = None) -> None:
        self.handlers = handlers or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, tool: str, **args: Any) -> Any:
        self.calls.append((tool, args))
        if tool not in self.handlers:
            raise KeyError(f"FakeToolClient has no handler for {tool}")
        h = self.handlers[tool]
        if callable(h):
            out = h(**args)
            if hasattr(out, "__await__"):
                out = await out
            return out
        return h

    def called(self, tool: str) -> list[dict[str, Any]]:
        return [a for t, a in self.calls if t == tool]


class FakeRetriever:
    """Returns the configured passages filtered by doc_type. passages: [(doc_type, text, Citation)]."""

    def __init__(self, passages: list[tuple[str, str, Citation]] | None = None) -> None:
        self.passages = passages or []
        self.queries: list[tuple[str, list[str]]] = []

    async def search(self, agent: str, query: str, doc_types: list[str], k: int = 5,
                     audience: str | None = None) -> list[tuple[str, Citation]]:
        self.queries.append((query, doc_types))
        return [(t, c) for dt, t, c in self.passages if dt in doc_types][:k]
