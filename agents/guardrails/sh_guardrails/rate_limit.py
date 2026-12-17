"""Per-user chat rate limit: 20 requests / 60 s sliding window, in memory (docs/05 §6.1).
Per-agent DAILY_TOKEN_BUDGET is enforced in sh_agents.llm.TokenBudget."""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindowLimiter:
    def __init__(self, limit: int = 20, window_seconds: float = 60.0) -> None:
        self.limit, self.window = limit, window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


USER_LIMITER = SlidingWindowLimiter(20, 60.0)


def allow_user(user_id: str) -> bool:
    return not user_id or USER_LIMITER.allow(user_id)
