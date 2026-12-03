"""In-process sliding-window rate limiter for public query and answer endpoints."""

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, Sequence

from fastapi import Depends, HTTPException, Request, status
from lectra_core.config import Settings, get_settings
from lectra_core.logging import get_logger

logger = get_logger("lectra.backend.rate_limit")


@dataclass
class RateLimitResult:
    """Outcome of a rate-limit evaluation."""

    allowed: bool
    retry_after_seconds: int
    headers: Dict[str, str]


class MemoryRateLimiter:
    """Thread-safe in-memory per-IP sliding-window rate limiter."""

    def __init__(
        self,
        rate_limit_per_minute: int = 10,
        rate_limit_per_hour: int = 100,
    ) -> None:
        self.limit_minute = rate_limit_per_minute
        self.limit_hour = rate_limit_per_hour
        self._lock = threading.Lock()
        self._requests: Dict[str, Deque[float]] = {}

    def check(self, client_ip: str) -> RateLimitResult:
        now = time.monotonic()
        minute_cutoff = now - 60.0
        hour_cutoff = now - 3600.0

        with self._lock:
            history = self._requests.setdefault(client_ip, deque())
            while history and history[0] <= hour_cutoff:
                history.popleft()

            hour_count = len(history)
            minute_count = sum(1 for ts in history if ts > minute_cutoff)

            if minute_count >= self.limit_minute:
                oldest_in_min = next((ts for ts in history if ts > minute_cutoff), now)
                retry_after = max(1, int(60.0 - (now - oldest_in_min)) + 1)
                return RateLimitResult(
                    allowed=False,
                    retry_after_seconds=retry_after,
                    headers={
                        "Retry-After": str(retry_after),
                        "X-RateLimit-Limit-Minute": str(self.limit_minute),
                        "X-RateLimit-Remaining-Minute": "0",
                    },
                )

            if hour_count >= self.limit_hour:
                oldest_in_hour = history[0] if history else now
                retry_after = max(1, int(3600.0 - (now - oldest_in_hour)) + 1)
                return RateLimitResult(
                    allowed=False,
                    retry_after_seconds=retry_after,
                    headers={
                        "Retry-After": str(retry_after),
                        "X-RateLimit-Limit-Hour": str(self.limit_hour),
                        "X-RateLimit-Remaining-Hour": "0",
                    },
                )

            history.append(now)
            return RateLimitResult(
                allowed=True,
                retry_after_seconds=0,
                headers={
                    "X-RateLimit-Limit-Minute": str(self.limit_minute),
                    "X-RateLimit-Remaining-Minute": str(
                        max(0, self.limit_minute - minute_count - 1)
                    ),
                },
            )


def get_client_ip(request: Request, trusted_proxies: Sequence[str]) -> str:
    """Resolve client IP, honoring X-Forwarded-For only from trusted proxies."""
    direct_ip = request.client.host if request.client else "unknown"
    if direct_ip in trusted_proxies:
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            first_hop = forwarded_for.split(",")[0].strip()
            if first_hop:
                return first_hop
    return direct_ip


def enforce_query_rate_limit(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> None:
    """FastAPI dependency enforcing per-IP rate limits on query/answer endpoints."""
    if not settings.rate_limit_enabled:
        return

    limiter: MemoryRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        limiter = MemoryRateLimiter(
            rate_limit_per_minute=settings.rate_limit_per_minute,
            rate_limit_per_hour=settings.rate_limit_per_hour,
        )
        request.app.state.rate_limiter = limiter

    client_ip = get_client_ip(request, settings.trusted_proxies)
    result = limiter.check(client_ip)
    if not result.allowed:
        logger.warning(
            "Query rate limit exceeded",
            extra={"client_ip": client_ip, "retry_after": result.retry_after_seconds},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded. Please retry after {result.retry_after_seconds} seconds."
            ),
            headers=result.headers,
        )
