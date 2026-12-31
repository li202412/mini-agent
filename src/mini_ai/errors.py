"""Error types raised by model adapters."""

from __future__ import annotations

from mini_agent.provider import ProviderError as KernelProviderError


class ProviderError(KernelProviderError):
    """A provider failure annotated with HTTP status and retry hints."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.kind = kind


__all__ = ["ProviderError"]
