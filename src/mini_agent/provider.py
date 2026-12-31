"""Model provider contract owned by the agent kernel."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from mini_agent.cancel import CancelToken
from mini_agent.messages import Message
from mini_agent.provider_events import ProviderEvent


class ProviderError(RuntimeError):
    """Raised when a provider request fails or returns an unusable stream."""


class ModelProvider(Protocol):
    """Provider-neutral streaming interface implemented by model adapters."""

    def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
        cache_key: str | None = None,
    ) -> AsyncIterator[ProviderEvent]: ...


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    """Snapshot of one call made to a provider, recorded by test doubles."""

    messages: list[Message]
    system_prompt: str
    tools: list[dict[str, Any]]
    cache_key: str | None = None
