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
            self._prune_if_needed(now, settings.rate_limit_max_keys)
            return False
        window.append(now)
        self._hits[key] = window
        self._prune_if_needed(now, settings.rate_limit_max_keys)
        return True

    def _prune_if_needed(self, now: float, max_keys: int) -> None:
        """Bound memory: drop idle keys first, then the least-recently-seen."""
        if max_keys <= 0 or len(self._hits) <= max_keys:
            return
        stale = [
            key for key, window in self._hits.items()
            if not window or now - window[-1] > 60.0
        ]
        for key in stale:
            self._hits.pop(key, None)
        if len(self._hits) > max_keys:
            ordered = sorted(
                self._hits.items(),
                key=lambda item: item[1][-1] if item[1] else 0.0,
            )
            for key, _ in ordered[: len(self._hits) - max_keys]:
                self._hits.pop(key, None)


_limiter: SlidingWindowLimiter | None = None


def get_limiter() -> SlidingWindowLimiter:
    global _limiter
    if _limiter is None:
        _limiter = SlidingWindowLimiter()
    return _limiter


def reset_limiter() -> None:
    global _limiter
    _limiter = None
