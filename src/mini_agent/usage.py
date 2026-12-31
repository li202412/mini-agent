"""Token usage types shared by provider events and session accounting."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Usage:
    """Token counts reported by a model provider for one request."""

    input_tokens: int = 0
    output_tokens: int = 0
