from __future__ import annotations

import time
from collections import deque

from ..config import get_settings


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return True
        now = time.monotonic()
        window = deque(self._hits.get(key, ()))
        limit = settings.rate_limit_per_minute
        while window and now - window[0] > 60.0:
            window.popleft()
        if len(window) >= limit:
            self._hits[key] = window
            return False
        window.append(now)
        self._hits[key] = window
        return True


_limiter: SlidingWindowLimiter | None = None


def get_limiter() -> SlidingWindowLimiter:
    global _limiter
    if _limiter is None:
        _limiter = SlidingWindowLimiter()
    return _limiter


def reset_limiter() -> None:
    global _limiter
    _limiter = None
