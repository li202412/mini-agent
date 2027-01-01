"""Approximate model metadata: context limits and token pricing.

The built-in table is a small, hand-maintained reference of list prices in
USD per million tokens. Providers change prices; override any entry in
``config.toml`` under ``[pricing."<model>"]`` with ``input_per_mtok`` and
``output_per_mtok``. Unknown models simply report no cost.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from mini_agent.usage import Usage

MILLION = 1_000_000


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """USD price per million input and output tokens."""

    input_per_mtok: float
    output_per_mtok: float

    def cost_for(self, usage: Usage) -> float:
        return (
            usage.input_tokens * self.input_per_mtok + usage.output_tokens * self.output_per_mtok
        ) / MILLION


# Reference list prices (USD / 1M tokens); intentionally tiny and overridable.
DEFAULT_PRICES: dict[str, ModelPrice] = {
    "gpt-4o-mini": ModelPrice(input_per_mtok=0.15, output_per_mtok=0.60),
    "gpt-4o": ModelPrice(input_per_mtok=2.50, output_per_mtok=10.00),
    "deepseek-chat": ModelPrice(input_per_mtok=0.27, output_per_mtok=1.10),
    "deepseek-reasoner": ModelPrice(input_per_mtok=0.55, output_per_mtok=2.19),
    "claude-sonnet-4-5": ModelPrice(input_per_mtok=3.0, output_per_mtok=15.0),
    "claude-sonnet-4-5-20250929": ModelPrice(input_per_mtok=3.0, output_per_mtok=15.0),
    "claude-3-5-sonnet-20241022": ModelPrice(input_per_mtok=3.0, output_per_mtok=15.0),
    "claude-3-5-haiku-20241022": ModelPrice(input_per_mtok=0.8, output_per_mtok=4.0),
}

# Context windows for well-known models; unknown models fall back to the
# configured context_limit.
DEFAULT_CONTEXT_LIMITS: dict[str, int] = {
    "gpt-4o-mini": 128_000,
    "gpt-4o": 128_000,
    "deepseek-chat": 64_000,
    "deepseek-reasoner": 64_000,
    "claude-sonnet-4-5": 200_000,
    "claude-sonnet-4-5-20250929": 200_000,
    "claude-3-5-sonnet-20241022": 200_000,
    "claude-3-5-haiku-20241022": 200_000,
}


def model_price(model: str, overrides: Mapping[str, ModelPrice] | None = None) -> ModelPrice | None:
    """Price for ``model``: explicit overrides win, then the built-in table."""
    if overrides and model in overrides:
        return overrides[model]
    return DEFAULT_PRICES.get(model)


def model_context_limit(model: str, overrides: Mapping[str, int] | None = None) -> int | None:
    """Context window advertised for ``model``, if known."""
    if overrides and model in overrides:
        return overrides[model]
    return DEFAULT_CONTEXT_LIMITS.get(model)


def cost_for_usage(
    model: str,
    usage: Usage | None,
    overrides: Mapping[str, ModelPrice] | None = None,
) -> float | None:
    """USD cost of one usage record, or ``None`` when the model has no price."""
    if usage is None:
        return None
    price = model_price(model, overrides)
    if price is None:
        return None
    return price.cost_for(usage)
