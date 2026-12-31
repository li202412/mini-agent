"""Deterministic scripted provider used by tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from mini_agent.cancel import CancelToken
from mini_agent.messages import Message
from mini_agent.provider import ProviderRequest
from mini_agent.provider_events import ProviderDone, ProviderEvent


@dataclass
class FakeProvider:
    """Deterministic provider that replays scripted event batches."""

    script: list[Sequence[ProviderEvent]] = field(default_factory=list)
    requests: list[ProviderRequest] = field(default_factory=list)

    async def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
        cache_key: str | None = None,
    ) -> AsyncIterator[ProviderEvent]:
        self.requests.append(
            ProviderRequest(
                messages=list(messages),
                system_prompt=system_prompt,
                tools=tools,
                cache_key=cache_key,
            )
        )
        batch = list(self.script.pop(0)) if self.script else [ProviderDone()]
        for event in batch:
            if cancel.cancelled:
                break
            yield event
