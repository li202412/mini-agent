import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

from mini_agent.cancel import CancelToken
from mini_ai.retry import (
    RetryPolicy,
    parse_retry_after,
    retry_delay,
    sleep_cancellable,
)


def test_retry_delay_grows_exponentially_and_is_capped() -> None:
    policy = RetryPolicy(base_delay=0.5, max_delay=2.0)

    assert retry_delay(1, policy) == 0.5
    assert retry_delay(2, policy) == 1.0
    assert retry_delay(3, policy) == 2.0
    assert retry_delay(4, policy) == 2.0


def test_retry_delay_honors_retry_after() -> None:
    policy = RetryPolicy(base_delay=0.5, max_delay=4.0)

    assert retry_delay(1, policy, retry_after=1.5) == 1.5
    assert retry_delay(1, policy, retry_after=30.0) == 4.0
    assert retry_delay(1, policy, retry_after=-1.0) == 0.0


def test_parse_retry_after_accepts_seconds_and_http_dates() -> None:
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("2") == 2.0
    assert parse_retry_after("1.5") == 1.5
    assert parse_retry_after("not-a-date") is None

    future = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    parsed = parse_retry_after(future)
    assert parsed is not None
    assert 0 < parsed <= 30

    past = format_datetime(datetime.now(UTC) - timedelta(seconds=30), usegmt=True)
    assert parse_retry_after(past) == 0.0


async def test_sleep_cancellable_returns_immediately_when_cancelled() -> None:
    cancel = CancelToken()
    cancel.cancel()

    assert await sleep_cancellable(10.0, cancel) is False


async def test_sleep_cancellable_completes_after_delay() -> None:
    assert await sleep_cancellable(0.01, CancelToken()) is True
    assert await sleep_cancellable(0.0, CancelToken()) is True


async def test_sleep_cancellable_wakes_up_on_cancel() -> None:
    cancel = CancelToken()

    async def trigger() -> None:
        await asyncio.sleep(0.01)
        cancel.cancel()

    task = asyncio.create_task(trigger())
    assert await sleep_cancellable(10.0, cancel) is False
    await task
