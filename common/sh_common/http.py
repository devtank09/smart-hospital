"""Resilient internal HTTP client (docs/02 §4): timeouts, retry with backoff, circuit breaker,
header propagation (Authorization, x-correlation-id, traceparent)."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

import httpx
from opentelemetry.propagate import inject

from sh_common.context import auth_header_var, get_correlation_id
from sh_common.errors import (
    AppError,
    AuthInvalid,
    Conflict,
    DependencyTimeout,
    DependencyUnavailable,
    Forbidden,
    NotFound,
    ValidationFailed,
)
from sh_common.telemetry import M

log = logging.getLogger(__name__)
IDEMPOTENT = {"GET", "PUT", "DELETE", "HEAD"}


class CircuitBreaker:
    def __init__(self, name: str, threshold: int = 5, reset_after: float = 30.0) -> None:
        self.name, self.threshold, self.reset_after = name, threshold, reset_after
        self.failures = 0
        self.opened_at: float | None = None
        self.state = "closed"

    def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            M.circuit_breaker_state_changes.add(1, {"target": self.name, "state": state})
            log.warning("circuit_breaker.state", extra={"target": self.name, "state": state})

    def allow(self) -> bool:
        if self.state == "open":
            if self.opened_at and time.monotonic() - self.opened_at >= self.reset_after:
                self._set("half_open")
                return True
            return False
        return True

    def success(self) -> None:
        self.failures = 0
        self._set("closed")

    def failure(self) -> None:
        self.failures += 1
        if self.state == "half_open" or self.failures >= self.threshold:
            self.opened_at = time.monotonic()
            self._set("open")


_STATUS_ERRORS: dict[int, type[AppError]] = {401: AuthInvalid, 403: Forbidden, 404: NotFound, 409: Conflict,
                                              422: ValidationFailed}


class ServiceClient:
    def __init__(self, base_url: str, name: str, connect_timeout: float = 2.0, read_timeout: float = 5.0,
                 retries: int = 3) -> None:
        self.base_url = base_url.rstrip("/")
        self.name = name
        self.retries = retries
        self.breaker = CircuitBreaker(name)
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(read_timeout,
                                                                                       connect=connect_timeout))

    def _headers(self, token: str | None, extra: dict | None, idempotency_key: str | None) -> dict:
        h = {"x-correlation-id": get_correlation_id()}
        auth = f"Bearer {token}" if token else auth_header_var.get()
        if auth:
            h["authorization"] = auth
        if idempotency_key:
            h["idempotency-key"] = idempotency_key
        inject(h)
        if extra:
            h.update(extra)
        return h

    async def request(self, method: str, path: str, *, token: str | None = None, json: Any = None,
                      params: dict | None = None, headers: dict | None = None,
                      idempotency_key: str | None = None) -> Any:
        method = method.upper()
        retryable = method in IDEMPOTENT or idempotency_key is not None
        attempts = self.retries + 1 if retryable else 1
        last: Exception | None = None
        for attempt in range(attempts):
            if not self.breaker.allow():
                raise DependencyUnavailable(f"{self.name} circuit open")
            try:
                r = await self._client.request(method, path, json=json, params=params,
                                               headers=self._headers(token, headers, idempotency_key))
            except httpx.TimeoutException as e:
                self.breaker.failure()
                last = DependencyTimeout(f"{self.name} timed out")
                last.__cause__ = e
            except httpx.TransportError as e:
                self.breaker.failure()
                last = DependencyUnavailable(f"{self.name} unavailable")
                last.__cause__ = e
            else:
                if r.status_code >= 500 or r.status_code == 429:
                    self.breaker.failure()
                    last = DependencyUnavailable(f"{self.name} returned {r.status_code}")
                else:
                    self.breaker.success()
                    if r.status_code >= 400:
                        err = (r.json().get("error", {}) if r.headers.get("content-type", "").startswith(
                            "application/json") else {})
                        cls = _STATUS_ERRORS.get(r.status_code, AppError)
                        raise cls(err.get("message", f"{self.name} error"), code=err.get("code"),
                                  http_status=r.status_code)
                    if r.status_code == 204 or not r.content:
                        return None
                    return r.json()
            if attempt < attempts - 1:
                await asyncio.sleep(min(0.2 * 2 ** attempt, 2) + random.random() * 0.1)
        assert last is not None
        raise last

    async def get(self, path: str, **kw) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, **kw) -> Any:
        return await self.request("POST", path, **kw)

    async def put(self, path: str, **kw) -> Any:
        return await self.request("PUT", path, **kw)

    async def aclose(self) -> None:
        await self._client.aclose()
