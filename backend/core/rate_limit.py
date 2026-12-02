"""
Dual-layer (IP + actor) in-memory sliding-window rate limiter.

Module: backend.core.rate_limit
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import math
import time


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    """Configuration for dual-layer IP and user/actor rate limits."""

    ip_limit: int = 100
    ip_window_seconds: int = 900
    user_limit: int = 1000
    user_window_seconds: int = 3600


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of a rate-limit check with standard response headers."""

    allowed: bool
    limit: int
    remaining: int
    reset_epoch: int
    retry_after_seconds: int | None = None

    def to_headers(self) -> dict[str, str]:
        """Serialize rate-limit metadata to standard HTTP headers."""
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(self.reset_epoch),
        }
        if not self.allowed and self.retry_after_seconds is not None:
            headers["Retry-After"] = str(self.retry_after_seconds)
        return headers


class DualLayerRateLimiter:
    """Sliding-window rate limiter enforcing both per-IP and per-actor quotas."""

    def __init__(self, config: RateLimitConfig | None = None) -> None:
        self.config = config or RateLimitConfig()
        self._ip_windows: dict[str, deque[float]] = defaultdict(deque)
        self._user_windows: dict[str, deque[float]] = defaultdict(deque)

    @staticmethod
    def _prune(bucket: deque[float], window_seconds: int, now: float) -> None:
        cutoff = now - window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check(
        self,
        ip_address: str,
        actor_id: str | None = None,
        now: float | None = None,
    ) -> RateLimitDecision:
        """Evaluate IP and actor quotas and return a RateLimitDecision."""
        current = time.time() if now is None else now
        ip_key = ip_address or "unknown"

        ip_bucket = self._ip_windows[ip_key]
        self._prune(ip_bucket, self.config.ip_window_seconds, current)

        user_bucket: deque[float] | None = None
        if actor_id:
            user_bucket = self._user_windows[actor_id]
            self._prune(user_bucket, self.config.user_window_seconds, current)

        ip_blocked = len(ip_bucket) >= self.config.ip_limit
        user_blocked = user_bucket is not None and len(user_bucket) >= self.config.user_limit

        if ip_blocked or user_blocked:
            retry_candidates: list[tuple[int, int]] = []
            if ip_blocked and ip_bucket:
                ip_retry = max(1, math.ceil(ip_bucket[0] + self.config.ip_window_seconds - current))
                retry_candidates.append((ip_retry, self.config.ip_limit))
            if user_blocked and user_bucket:
                user_retry = max(
                    1, math.ceil(user_bucket[0] + self.config.user_window_seconds - current)
                )
                retry_candidates.append((user_retry, self.config.user_limit))

            retry_after, limit = max(retry_candidates, key=lambda item: item[0])
            return RateLimitDecision(
                allowed=False,
                limit=limit,
                remaining=0,
                reset_epoch=math.ceil(current + retry_after),
                retry_after_seconds=retry_after,
            )

        ip_bucket.append(current)
        if user_bucket is not None:
            user_bucket.append(current)

        ip_rem = max(0, self.config.ip_limit - len(ip_bucket))
        ip_reset = math.ceil(ip_bucket[0] + self.config.ip_window_seconds)

        if user_bucket is not None:
            user_rem = max(0, self.config.user_limit - len(user_bucket))
            user_reset = math.ceil(user_bucket[0] + self.config.user_window_seconds)
            if user_rem < ip_rem:
                return RateLimitDecision(
                    allowed=True,
                    limit=self.config.user_limit,
                    remaining=user_rem,
                    reset_epoch=user_reset,
                )

        return RateLimitDecision(
            allowed=True,
            limit=self.config.ip_limit,
            remaining=ip_rem,
            reset_epoch=ip_reset,
        )
