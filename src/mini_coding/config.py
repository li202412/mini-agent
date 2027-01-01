"""Runtime configuration loaded from CLI flags, environment variables, and config.toml."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from mini_ai.anthropic import (
    DEFAULT_ANTHROPIC_BASE_URL,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_MAX_TOKENS,
)
from mini_ai.env import env_api_key, env_base_url, env_model
from mini_ai.pricing import ModelPrice, model_context_limit
from mini_coding.approvals import APPROVAL_MODES, ApprovalMode
from mini_coding.config_file import PROVIDER_KINDS, ConfigError, load_config_file
from mini_coding.policy import CommandPolicy
from mini_coding.sandbox import DEFAULT_SANDBOX, DEFAULT_SANDBOX_IMAGE, SANDBOX_MODES

__all__ = [
    "DEFAULT_ANTHROPIC_BASE_URL",
    "DEFAULT_ANTHROPIC_MODEL",
    "DEFAULT_BASE_URL",
    "DEFAULT_COMPACT_THRESHOLD",
    "DEFAULT_CONTEXT_LIMIT",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_MODEL",
    "DEFAULT_REQUEST_TIMEOUT",
    "DEFAULT_RETRY_MAX_ATTEMPTS",
    "DEFAULT_SANDBOX",
    "DEFAULT_SANDBOX_IMAGE",
    "DEFAULT_SYSTEM_PROMPT",
    "MIN_KEEP_TOKENS",
    "PROVIDER_KINDS",
    "ConfigError",
    "Settings",
    "load_settings",
]

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_MAX_TURNS = 12
DEFAULT_CONTEXT_LIMIT = 128_000
DEFAULT_COMPACT_THRESHOLD = 0.8
DEFAULT_RETRY_MAX_ATTEMPTS = 3
DEFAULT_REQUEST_TIMEOUT = 120.0
DEFAULT_MAX_OUTPUT_TOKENS = DEFAULT_MAX_TOKENS
MIN_KEEP_TOKENS = 64
DEFAULT_SYSTEM_PROMPT = """\
You are mini, a concise coding assistant working inside the user's project directory.
Use the available tools to read, edit, and run code instead of guessing.
Prefer small, focused changes and explain what you changed when you finish."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Resolved settings for one mini-agent process."""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    provider: str = "openai"
    workspace: Path = field(default_factory=Path.cwd)
    max_turns: int = DEFAULT_MAX_TURNS
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    context_limit: int = DEFAULT_CONTEXT_LIMIT
    compact_threshold: float = DEFAULT_COMPACT_THRESHOLD
    compact_keep_tokens: int | None = None
    compaction_enabled: bool = True
    retry_max_attempts: int = DEFAULT_RETRY_MAX_ATTEMPTS
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    agents_md_enabled: bool = True
    approval_mode: ApprovalMode = "ask"
    parallel_tool_calls: bool = True
    wrap_up_final_turn: bool = True
    command_policy: CommandPolicy = field(default_factory=CommandPolicy)
    audit_log: bool = True
    sandbox: str = DEFAULT_SANDBOX
    sandbox_image: str = DEFAULT_SANDBOX_IMAGE
    pricing: dict[str, ModelPrice] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.max_turns < 1:
            raise ConfigError("max_turns must be at least 1")
        if self.context_limit < 1:
            raise ConfigError("context_limit must be at least 1")
        if not 0 < self.compact_threshold <= 1:
            raise ConfigError("compact_threshold must be in (0, 1]")
        if self.compact_keep_tokens is not None and self.compact_keep_tokens < 1:
            raise ConfigError("compact_keep_tokens must be at least 1")
        if self.retry_max_attempts < 1:
            raise ConfigError("retry_max_attempts must be at least 1")
        if self.request_timeout <= 0:
            raise ConfigError("request_timeout must be a positive number")
        if self.provider not in PROVIDER_KINDS:
            raise ConfigError(f"invalid provider: {self.provider!r} (expected openai or anthropic)")
        if self.max_output_tokens < 1:
            raise ConfigError("max_output_tokens must be at least 1")
        if self.sandbox not in SANDBOX_MODES:
            raise ConfigError(f"invalid sandbox: {self.sandbox!r} (expected local or docker)")
        if not self.sandbox_image.strip():
            raise ConfigError("sandbox_image must be a non-empty string")
        if self.approval_mode not in APPROVAL_MODES:
            raise ConfigError(
                f"invalid approval mode: {self.approval_mode!r} (expected ask, auto, or readonly)"
            )
        if self.api_key and any(not 33 <= ord(char) <= 126 for char in self.api_key):
            raise ConfigError(
                "invalid API key: contains whitespace or non-ASCII characters; "
                "check MINI_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY"
            )
        object.__setattr__(self, "workspace", Path(self.workspace).expanduser().resolve())
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))

    @property
    def trigger_tokens(self) -> int:
        """Estimated request size at which automatic compaction kicks in."""
        return int(self.context_limit * self.compact_threshold)

    @property
    def keep_tokens(self) -> int:
        """How many recent tokens compaction keeps verbatim."""
        if self.compact_keep_tokens is not None:
            return self.compact_keep_tokens
        return max(MIN_KEEP_TOKENS, self.context_limit // 5)


def load_settings(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    max_output_tokens: int | None = None,
    workspace: Path | None = None,
    max_turns: int | None = None,
    context_limit: int | None = None,
    compaction_enabled: bool | None = None,
    retry_max_attempts: int | None = None,
    agents_md_enabled: bool | None = None,
    approval_mode: str | None = None,
    parallel_tool_calls: bool | None = None,
    wrap_up_final_turn: bool | None = None,
    sandbox: str | None = None,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
) -> Settings:
    """Build settings from explicit values, env vars, then config.toml."""
    environment = os.environ if env is None else env
    file_config = load_config_file(config_path)
    raw_provider = provider or environment.get("MINI_PROVIDER") or file_config.provider or "openai"
    resolved_provider = raw_provider.strip().lower()
    if resolved_provider not in PROVIDER_KINDS:
        raise ConfigError(f"invalid provider: {raw_provider!r} (expected openai or anthropic)")
    is_anthropic = resolved_provider == "anthropic"
    if is_anthropic:
        resolved_key = (
            api_key
            or (environment.get("MINI_API_KEY") or "").strip()
            or (environment.get("ANTHROPIC_API_KEY") or "").strip()
            or file_config.api_key
            or (environment.get("OPENAI_API_KEY") or "").strip()
        )
    else:
        resolved_key = api_key or env_api_key(environment) or file_config.api_key or ""
    anthropic_base_env = environment.get("ANTHROPIC_BASE_URL") if is_anthropic else None
    resolved_base = (
        base_url
        or env_base_url(environment)
        or (anthropic_base_env if anthropic_base_env else None)
        or file_config.base_url
        or (DEFAULT_ANTHROPIC_BASE_URL if is_anthropic else DEFAULT_BASE_URL)
    )
    resolved_model = (
        model
        or env_model(environment)
        or file_config.model
        or (DEFAULT_ANTHROPIC_MODEL if is_anthropic else DEFAULT_MODEL)
    )
    resolved_max_output = max_output_tokens
    if resolved_max_output is None:
        raw_max_output = environment.get("MINI_MAX_OUTPUT_TOKENS")
        if raw_max_output:
            try:
                resolved_max_output = int(raw_max_output)
            except ValueError as exc:
                raise ConfigError(f"invalid MINI_MAX_OUTPUT_TOKENS: {raw_max_output!r}") from exc
        elif file_config.max_output_tokens is not None:
            resolved_max_output = file_config.max_output_tokens
    resolved_limit = context_limit
    if resolved_limit is None:
        raw_limit = environment.get("MINI_CONTEXT_LIMIT")
        if raw_limit:
            try:
                resolved_limit = int(raw_limit)
            except ValueError as exc:
                raise ConfigError(f"invalid MINI_CONTEXT_LIMIT: {raw_limit!r}") from exc
        elif file_config.context_limit is not None:
            resolved_limit = file_config.context_limit
    resolved_max_turns = max_turns if max_turns is not None else file_config.max_turns
    resolved_compaction = compaction_enabled
    if resolved_compaction is None:
        resolved_compaction = (
            file_config.compaction_enabled if file_config.compaction_enabled is not None else True
        )
    resolved_retries = (
        retry_max_attempts if retry_max_attempts is not None else file_config.retry_max_attempts
    )
    resolved_timeout = _env_request_timeout(environment)
    if resolved_timeout is None:
        resolved_timeout = (
            file_config.request_timeout
            if file_config.request_timeout is not None
            else DEFAULT_REQUEST_TIMEOUT
        )
    resolved_agents_md = agents_md_enabled
    if resolved_agents_md is None:
        resolved_agents_md = file_config.agents_md if file_config.agents_md is not None else True
    resolved_approval = (
        approval_mode or environment.get("MINI_APPROVAL") or file_config.approval or "ask"
    )
    resolved_parallel = parallel_tool_calls
    if resolved_parallel is None:
        env_parallel = _env_parallel_tools(environment)
        if env_parallel is not None:
            resolved_parallel = env_parallel
        elif file_config.parallel_tools is not None:
            resolved_parallel = file_config.parallel_tools
        else:
            resolved_parallel = True
    resolved_wrap_up = wrap_up_final_turn
    if resolved_wrap_up is None:
        resolved_wrap_up = (
            file_config.wrap_up_final_turn if file_config.wrap_up_final_turn is not None else True
        )
    resolved_sandbox = (
        sandbox or _env_sandbox(environment) or file_config.sandbox or DEFAULT_SANDBOX
    )
    resolved_sandbox_image = file_config.sandbox_image or DEFAULT_SANDBOX_IMAGE
    return Settings(
        api_key=resolved_key,
        base_url=resolved_base,
        model=resolved_model,
        provider=resolved_provider,
        max_output_tokens=(
            resolved_max_output if resolved_max_output is not None else DEFAULT_MAX_OUTPUT_TOKENS
        ),
        workspace=(workspace or Path.cwd()),
        max_turns=resolved_max_turns if resolved_max_turns is not None else DEFAULT_MAX_TURNS,
        context_limit=(
            resolved_limit
            if resolved_limit is not None
            else model_context_limit(resolved_model) or DEFAULT_CONTEXT_LIMIT
        ),
        compact_threshold=(
            file_config.compact_threshold
            if file_config.compact_threshold is not None
            else DEFAULT_COMPACT_THRESHOLD
        ),
        compaction_enabled=resolved_compaction,
        retry_max_attempts=(
            resolved_retries if resolved_retries is not None else DEFAULT_RETRY_MAX_ATTEMPTS
        ),
        request_timeout=resolved_timeout,
        agents_md_enabled=resolved_agents_md,
        approval_mode=cast(ApprovalMode, resolved_approval),
        parallel_tool_calls=resolved_parallel,
        wrap_up_final_turn=resolved_wrap_up,
        command_policy=file_config.policy,
        audit_log=file_config.audit_log if file_config.audit_log is not None else True,
        sandbox=resolved_sandbox,
        sandbox_image=resolved_sandbox_image,
        pricing=file_config.pricing,
    )


def _env_request_timeout(environment: Mapping[str, str]) -> float | None:
    raw = environment.get("MINI_REQUEST_TIMEOUT")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"invalid MINI_REQUEST_TIMEOUT: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"invalid MINI_REQUEST_TIMEOUT: {raw!r}")
    return value


def _env_sandbox(environment: Mapping[str, str]) -> str | None:
    raw = environment.get("MINI_SANDBOX")
    if not raw:
        return None
    value = raw.strip().lower()
    if value not in SANDBOX_MODES:
        raise ConfigError(f"invalid MINI_SANDBOX: {raw!r}")
    return value


def _env_parallel_tools(environment: Mapping[str, str]) -> bool | None:
    raw = environment.get("MINI_PARALLEL_TOOLS")
    if not raw:
        return None
    lowered = raw.strip().lower()
    if lowered in {"0", "false", "off", "no"}:
        return False
    if lowered in {"1", "true", "on", "yes"}:
        return True
    raise ConfigError(f"invalid MINI_PARALLEL_TOOLS: {raw!r}")
