"""Rate limiting, daily live-LLM budget cap, and configurable scan guardrails."""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, date, datetime


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def get_max_emails_per_scan() -> int:
    """Return max allowed emails per /scan request (bounded positive int)."""
    return max(1, _env_int("MAX_EMAILS_PER_SCAN", 50))


def get_chat_rate_limit_per_min() -> int:
    """Return allowed /chat requests per client IP per minute."""
    return max(1, _env_int("RATE_LIMIT_CHAT_PER_MIN", 15))


def get_scan_rate_limit_per_min() -> int:
    """Return allowed /scan requests per client IP per minute."""
    return max(1, _env_int("RATE_LIMIT_SCAN_PER_MIN", 5))


def get_daily_live_llm_budget() -> int:
    """Return max live LLM calls allowed per UTC day (0 disables the cap)."""
    return max(0, _env_int("MAX_DAILY_LIVE_LLM_CALLS", 200))


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after_seconds: int = 0


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client identifier."""

    def __init__(self, *, max_requests: int, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, *, now: float | None = None) -> RateLimitResult:
        current = time.monotonic() if now is None else now
        cutoff = current - self.window_seconds
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                wait = max(1, int((bucket[0] + self.window_seconds) - current) + 1)
                return RateLimitResult(allowed=False, retry_after_seconds=wait)
            bucket.append(current)
            return RateLimitResult(allowed=True)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class DailyCallBudget:
    """Thread-safe per-UTC-day cap on live LLM calls to prevent runaway API spend."""

    def __init__(self, *, max_calls_per_day: int) -> None:
        self.max_calls_per_day = max_calls_per_day
        self._day: date = datetime.now(UTC).date()
        self._used: int = 0
        self._lock = threading.Lock()

    def _roll_day(self, today: date) -> None:
        if today != self._day:
            self._day = today
            self._used = 0

    def try_consume(self, count: int = 1, *, today: date | None = None) -> bool:
        if self.max_calls_per_day <= 0:
            return True
        current_day = today or datetime.now(UTC).date()
        with self._lock:
            self._roll_day(current_day)
            if self._used + count > self.max_calls_per_day:
                return False
            self._used += count
            return True

    def remaining(self, *, today: date | None = None) -> int | None:
        if self.max_calls_per_day <= 0:
            return None
        current_day = today or datetime.now(UTC).date()
        with self._lock:
            self._roll_day(current_day)
            return max(0, self.max_calls_per_day - self._used)

    def reset(self) -> None:
        with self._lock:
            self._day = datetime.now(UTC).date()
            self._used = 0
