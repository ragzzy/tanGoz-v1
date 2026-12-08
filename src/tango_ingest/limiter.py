"""Request pacing and quota accounting for one Tango account."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from tango import RateLimitInfo

log = logging.getLogger(__name__)


class QuotaExhausted(Exception):
    """Raised when this run must stop to protect the daily quota. Resume after the reset."""

    def __init__(self, reason: str, wait_seconds: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.wait_seconds = wait_seconds


class Limiter:
    """Paces requests to the per-minute burst limit and stops before the daily quota runs out.

    * Burst: at most ``per_minute`` requests a minute, adjusted to ``X-RateLimit-Burst-Limit``.
    * Daily: stops when ``X-RateLimit-Daily-Remaining`` falls to the reserve kept for other jobs
      (``reserve_pct`` of the daily limit), or when this invocation's ``budget`` is spent.
    """

    def __init__(
        self,
        per_minute: int = 100,
        budget: int | None = None,
        reserve_pct: int = 0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.interval = 60.0 / max(per_minute, 1)
        self.budget = budget
        self.reserve_pct = reserve_pct
        self.used = 0
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self.info: RateLimitInfo | None = None

    # -------------------------------------------------------------- quota view

    @property
    def daily_limit(self) -> int | None:
        return self.info.daily_limit if self.info else None

    @property
    def daily_remaining(self) -> int | None:
        return self.info.daily_remaining if self.info else None

    @property
    def reserve(self) -> int:
        limit = self.daily_limit
        if not limit or not self.reserve_pct:
            return 0
        return int(limit * self.reserve_pct / 100)

    def available(self) -> int | None:
        """Requests this invocation may still send, or None when unknown and unbounded."""
        options = []
        if self.budget is not None:
            options.append(self.budget - self.used)
        if self.daily_remaining is not None:
            options.append(self.daily_remaining - self.reserve)
        return max(min(options), 0) if options else None

    # -------------------------------------------------------------- pacing

    def acquire(self) -> None:
        """Wait for the next request slot, or raise QuotaExhausted."""
        if self.budget is not None and self.used >= self.budget:
            raise QuotaExhausted(f"request budget of {self.budget} for this run is spent")
        remaining = self.daily_remaining
        if remaining is not None and remaining <= self.reserve:
            reset = self.info.daily_reset if self.info else None
            raise QuotaExhausted(
                f"daily quota down to {remaining} (reserve {self.reserve}); resume after the reset",
                wait_seconds=reset,
            )
        info = self.info
        if info and info.burst_remaining is not None and info.burst_remaining <= 0 and info.burst_reset:
            log.info("burst window spent; waiting %ss", info.burst_reset)
            self._sleep(float(info.burst_reset))
            self._last = self._clock()
        now = self._clock()
        if self._last is not None:
            wait = self._last + self.interval - now
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
        self._last = now
        self.used += 1

    def observe(self, info: RateLimitInfo) -> None:
        """Record the rate-limit headers from the latest response."""
        self.info = info
        if info.burst_limit:
            self.interval = 60.0 / info.burst_limit


def rate_limit_info(headers) -> RateLimitInfo:
    """Parse X-RateLimit-* headers into the SDK's RateLimitInfo."""

    def num(name: str) -> int | None:
        value = headers.get(name)
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    return RateLimitInfo(
        limit=num("X-RateLimit-Limit"),
        remaining=num("X-RateLimit-Remaining"),
        reset=num("X-RateLimit-Reset"),
        daily_limit=num("X-RateLimit-Daily-Limit"),
        daily_remaining=num("X-RateLimit-Daily-Remaining"),
        daily_reset=num("X-RateLimit-Daily-Reset"),
        burst_limit=num("X-RateLimit-Burst-Limit"),
        burst_remaining=num("X-RateLimit-Burst-Remaining"),
        burst_reset=num("X-RateLimit-Burst-Reset"),
    )
