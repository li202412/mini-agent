"""A tiny cooperative cancellation primitive shared by loop, provider, and tools."""

from __future__ import annotations

import asyncio


class CancelToken:
    """One-shot cancellation flag backed by an asyncio event."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    async def wait(self) -> None:
        await self._event.wait()
