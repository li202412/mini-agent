"""Retry policy, Retry-After parsing, and cancellable backoff."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from mini_agent.cancel import CancelToken

DEFAULT_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How many times and how patiently to retry a failed provider request."""

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    retryable_status: frozenset[int] = field(default_factory=lambda: DEFAULT_RETRYABLE_STATUS)


def retry_delay(attempt: int, policy: RetryPolicy, retry_after: float | None = None) -> float:
    """Delay before retry number ``attempt`` (1-based), honoring ``Retry-After``."""
    if retry_after is not None:
        return min(max(retry_after, 0.0), policy.max_delay)
    return min(policy.base_delay * (2 ** (attempt - 1)), policy.max_delay)


def parse_retry_after(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header (seconds or HTTP-date) into seconds."""
    if not value:
        return None
    raw = value.strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    return max(0.0, (target - datetime.now(UTC)).total_seconds())


async def sleep_cancellable(seconds: float, cancel: CancelToken) -> bool:
    """Sleep up to ``seconds``; return ``False`` when cancelled instead."""
    if cancel.cancelled:
        return False
    if seconds <= 0:
        return True
    try:
        await asyncio.wait_for(cancel.wait(), timeout=seconds)
    except TimeoutError:
        return True
    return False
