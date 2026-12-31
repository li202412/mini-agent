"""mini-ai: OpenAI-compatible model adapters built on the mini-agent kernel."""

from mini_ai.errors import ProviderError
from mini_ai.fake import FakeProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider

__all__ = ["FakeProvider", "OpenAICompatibleProvider", "ProviderError"]
