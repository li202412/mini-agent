"""Runtime configuration loaded from CLI flags and environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_MAX_TURNS = 12
DEFAULT_SYSTEM_PROMPT = """\
You are mini, a concise coding assistant working inside the user's project directory.
Use the available tools to read, edit, and run code instead of guessing.
Prefer small, focused changes and explain what you changed when you finish."""


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Resolved settings for one mini-agent process."""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    workspace: Path = field(default_factory=Path.cwd)
    max_turns: int = DEFAULT_MAX_TURNS
    system_prompt: str = DEFAULT_SYSTEM_PROMPT

    def __post_init__(self) -> None:
        if self.max_turns < 1:
            raise ConfigError("max_turns must be at least 1")
        object.__setattr__(self, "workspace", Path(self.workspace).expanduser().resolve())
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))


def load_settings(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    workspace: Path | None = None,
    max_turns: int | None = None,
    env: Mapping[str, str] | None = None,
) -> Settings:
    """Build settings from explicit values, falling back to environment variables."""
    environment = os.environ if env is None else env
    resolved_key = (
        api_key or environment.get("MINI_API_KEY") or environment.get("OPENAI_API_KEY") or ""
    )
    resolved_base = base_url or environment.get("MINI_BASE_URL") or DEFAULT_BASE_URL
    resolved_model = model or environment.get("MINI_MODEL") or DEFAULT_MODEL
    return Settings(
        api_key=resolved_key,
        base_url=resolved_base,
        model=resolved_model,
        workspace=(workspace or Path.cwd()),
        max_turns=max_turns if max_turns is not None else DEFAULT_MAX_TURNS,
    )
