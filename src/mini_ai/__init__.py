"""mini-ai: OpenAI-compatible and Anthropic model adapters for the mini-agent kernel."""

from mini_ai.anthropic import AnthropicProvider
from mini_ai.errors import ProviderError
from mini_ai.fake import FakeProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider

__all__ = ["AnthropicProvider", "FakeProvider", "OpenAICompatibleProvider", "ProviderError"]
