"""
Dual-layer rate limiting (IP + user/actor) tests for Part 2.

Module: backend.tests.test_rate_limiting
"""

from __future__ import annotations

import pytest

from backend.core.rate_limit import (
    DualLayerRateLimiter,
    RateLimitConfig,
    RateLimitDecision,
)


def test_rate_limiter_allows_within_limits_and_emits_headers() -> None:
    """Requests within IP and actor limits succeed and include standard rate-limit headers."""
    limiter = DualLayerRateLimiter(
        RateLimitConfig(
            ip_limit=5,
            ip_window_seconds=900,
            user_limit=10,
            user_window_seconds=3600,
        )
    )

    decision = limiter.check(ip_address="198.51.100.10", actor_id="actor-1", now=1000.0)
    assert isinstance(decision, RateLimitDecision)
    assert decision.allowed is True
    assert decision.limit == 5
    assert decision.remaining == 4
    assert decision.reset_epoch >= 1000
    assert decision.retry_after_seconds is None

    headers = decision.to_headers()
    assert headers["X-RateLimit-Limit"] == "5"
    assert headers["X-RateLimit-Remaining"] == "4"
    assert "X-RateLimit-Reset" in headers
    assert "Retry-After" not in headers


def test_ip_rate_limit_blocks_excess_requests_with_retry_after() -> None:
    """Exceeding IP limit denies request with Retry-After and zero remaining quota."""
    limiter = DualLayerRateLimiter(
        RateLimitConfig(
            ip_limit=2,
            ip_window_seconds=900,
            user_limit=100,
            user_window_seconds=3600,
        )
    )

    assert limiter.check(ip_address="198.51.100.20", actor_id="actor-1", now=1000.0).allowed is True
    assert limiter.check(ip_address="198.51.100.20", actor_id="actor-2", now=1001.0).allowed is True

    blocked = limiter.check(ip_address="198.51.100.20", actor_id="actor-3", now=1002.0)
    assert blocked.allowed is False
    assert blocked.remaining == 0
    assert blocked.retry_after_seconds is not None
    assert blocked.retry_after_seconds > 0

    headers = blocked.to_headers()
    assert headers["X-RateLimit-Remaining"] == "0"
    assert int(headers["Retry-After"]) == blocked.retry_after_seconds


def test_user_rate_limit_blocks_across_different_ips() -> None:
    """Exceeding user/actor limit blocks that actor even when rotating source IP addresses."""
    limiter = DualLayerRateLimiter(
        RateLimitConfig(
            ip_limit=100,
            ip_window_seconds=900,
            user_limit=2,
            user_window_seconds=3600,
        )
    )

    assert limiter.check(ip_address="198.51.100.1", actor_id="actor-heavy", now=2000.0).allowed is True
    assert limiter.check(ip_address="198.51.100.2", actor_id="actor-heavy", now=2001.0).allowed is True

    blocked = limiter.check(ip_address="198.51.100.3", actor_id="actor-heavy", now=2002.0)
    assert blocked.allowed is False
    assert blocked.retry_after_seconds is not None

    # Another actor on a fresh IP remains unaffected.
    other = limiter.check(ip_address="198.51.100.4", actor_id="actor-clean", now=2002.0)
    assert other.allowed is True


def test_rate_limit_window_resets_after_expiry() -> None:
    """Expired rate-limit window restores quota for subsequent requests."""
    limiter = DualLayerRateLimiter(
        RateLimitConfig(
            ip_limit=1,
            ip_window_seconds=60,
            user_limit=10,
            user_window_seconds=3600,
        )
    )

    assert limiter.check(ip_address="198.51.100.99", actor_id="actor-1", now=5000.0).allowed is True
    assert limiter.check(ip_address="198.51.100.99", actor_id="actor-1", now=5010.0).allowed is False
    assert limiter.check(ip_address="198.51.100.99", actor_id="actor-1", now=5061.0).allowed is True
