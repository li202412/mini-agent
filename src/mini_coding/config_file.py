"""User-level ``config.toml`` loading and validation."""

from __future__ import annotations

import logging
import os
import re
import tomllib
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mini_ai.pricing import ModelPrice
from mini_coding import paths
from mini_coding.approvals import APPROVAL_MODES
from mini_coding.policy import CommandPolicy
from mini_coding.sandbox import SANDBOX_MODES

CONFIG_FILENAME = "config.toml"
DEFAULT_MCP_TIMEOUT_SECONDS = 30.0
PROVIDER_KINDS = ("openai", "anthropic")

logger = logging.getLogger(__name__)

_KNOWN_KEYS = frozenset(
    {
        "api_key",
        "base_url",
        "model",
        "provider",
        "request_timeout",
        "max_output_tokens",
        "max_turns",
        "context_limit",
        "compact_threshold",
        "compaction_enabled",
        "retry_max_attempts",
        "agents_md",
        "approval",
        "parallel_tools",
        "wrap_up_final_turn",
        "mcp_servers",
        "policy",
        "audit_log",
        "sandbox",
        "sandbox_image",
        "pricing",
    }
)
_POLICY_KEYS = frozenset({"deny_commands", "allow_commands"})


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class McpServerSpec:
    """One MCP server declared under ``[mcp_servers.<name>]`` in config.toml."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = DEFAULT_MCP_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class FileConfig:
    """Values parsed from config.toml; ``None`` means the key was not set."""

    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    provider: str | None = None
    request_timeout: float | None = None
    max_output_tokens: int | None = None
    max_turns: int | None = None
    context_limit: int | None = None
    compact_threshold: float | None = None
    compaction_enabled: bool | None = None
    retry_max_attempts: int | None = None
    agents_md: bool | None = None
    approval: str | None = None
    parallel_tools: bool | None = None
    wrap_up_final_turn: bool | None = None
    policy: CommandPolicy = field(default_factory=CommandPolicy)
    audit_log: bool | None = None
    sandbox: str | None = None
    sandbox_image: str | None = None
    pricing: dict[str, ModelPrice] = field(default_factory=dict)
    mcp_servers: dict[str, McpServerSpec] = field(default_factory=dict)


def load_config_file(path: Path | None = None) -> FileConfig:
    """Load config.toml from ``path`` or ``$MINI_HOME/config.toml``."""
    config_path = path if path is not None else paths.mini_home() / CONFIG_FILENAME
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return FileConfig()
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc
    _warn_if_permissive(config_path)
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc

    unknown = sorted(set(data) - _KNOWN_KEYS)
    if unknown:
        raise ConfigError(f"unknown key(s) in {config_path}: {', '.join(unknown)}")
    return FileConfig(
        api_key=_optional_str(data, "api_key"),
        base_url=_optional_str(data, "base_url"),
        model=_optional_str(data, "model"),
        provider=_optional_provider(data),
        request_timeout=_optional_positive_number(data, "request_timeout"),
        max_output_tokens=_optional_int(data, "max_output_tokens", minimum=1),
        max_turns=_optional_int(data, "max_turns", minimum=1),
        context_limit=_optional_int(data, "context_limit", minimum=1),
        compact_threshold=_optional_threshold(data, "compact_threshold"),
        compaction_enabled=_optional_bool(data, "compaction_enabled"),
        retry_max_attempts=_optional_int(data, "retry_max_attempts", minimum=1),
        agents_md=_optional_bool(data, "agents_md"),
        approval=_optional_approval(data),
        parallel_tools=_optional_bool(data, "parallel_tools"),
        wrap_up_final_turn=_optional_bool(data, "wrap_up_final_turn"),
        policy=_parse_policy(data.get("policy")),
        audit_log=_optional_bool(data, "audit_log"),
        sandbox=_optional_sandbox(data),
        sandbox_image=_optional_sandbox_image(data),
        pricing=_parse_pricing(data.get("pricing")),
        mcp_servers=_parse_mcp_servers(data.get("mcp_servers")),
    )


def _warn_if_permissive(path: Path) -> None:
    if os.name == "nt":
        return
    with suppress(OSError):
        if path.stat().st_mode & 0o077:
            logger.warning(
                "config file %s is readable by other users; run chmod 600 %s",
                path,
                path,
            )


def _optional_str(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _optional_bool(data: dict[str, Any], key: str) -> bool | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be true or false")
    return value


def _optional_positive_number(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(f"{key} must be a positive number")
    return float(value)


def _optional_int(data: dict[str, Any], key: str, *, minimum: int) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key} must be an integer")
    if value < minimum:
        raise ConfigError(f"{key} must be at least {minimum}")
    return value


def _optional_threshold(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number")
    if not 0 < value <= 1:
        raise ConfigError(f"{key} must be in (0, 1]")
    return float(value)


def _optional_provider(data: dict[str, Any]) -> str | None:
    value = data.get("provider")
    if value is None:
        return None
    if not isinstance(value, str) or value not in PROVIDER_KINDS:
        raise ConfigError("provider must be one of: openai, anthropic")
    return value


def _optional_approval(data: dict[str, Any]) -> str | None:
    value = data.get("approval")
    if value is None:
        return None
    if not isinstance(value, str) or value not in APPROVAL_MODES:
        raise ConfigError("approval must be one of: ask, auto, readonly")
    return value


def _optional_sandbox(data: dict[str, Any]) -> str | None:
    value = data.get("sandbox")
    if value is None:
        return None
    if not isinstance(value, str) or value not in SANDBOX_MODES:
        raise ConfigError("sandbox must be one of: local, docker")
    return value


def _optional_sandbox_image(data: dict[str, Any]) -> str | None:
    value = data.get("sandbox_image")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("sandbox_image must be a non-empty string")
    return value.strip()


def _parse_policy(raw: Any) -> CommandPolicy:
    if raw is None:
        return CommandPolicy()
    if not isinstance(raw, dict):
        raise ConfigError("policy must be a table")
    unknown = sorted(set(raw) - _POLICY_KEYS)
    if unknown:
        raise ConfigError(f"unknown policy key(s): {', '.join(unknown)}")
    return CommandPolicy(
        deny_commands=_regex_list(raw, "deny_commands"),
        allow_commands=_regex_list(raw, "allow_commands"),
    )


def _regex_list(data: dict[str, Any], key: str) -> tuple[str, ...]:
    raw = data.get(key)
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"policy.{key} must be an array of regex strings")
    patterns: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item:
            raise ConfigError(f"policy.{key} must be an array of non-empty regex strings")
        try:
            re.compile(item)
        except re.error as exc:
            raise ConfigError(f"invalid regex in policy.{key}: {item!r}: {exc}") from exc
        patterns.append(item)
    return tuple(patterns)


_PRICE_KEYS = frozenset({"input_per_mtok", "output_per_mtok"})


def _parse_pricing(raw: Any) -> dict[str, ModelPrice]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("pricing must be a table keyed by model name")
    prices: dict[str, ModelPrice] = {}
    for model, entry in raw.items():
        if not isinstance(model, str) or not model.strip():
            raise ConfigError("pricing model names must be non-empty strings")
        if not isinstance(entry, dict):
            raise ConfigError(f"pricing.{model} must be a table")
        unknown = sorted(set(entry) - _PRICE_KEYS)
        if unknown:
            raise ConfigError(f"unknown pricing key(s) for {model}: {', '.join(unknown)}")
        values: dict[str, float] = {}
        for key in sorted(_PRICE_KEYS):
            value = entry.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ConfigError(f"pricing.{model}.{key} must be a non-negative number")
            values[key] = float(value)
        prices[model] = ModelPrice(
            input_per_mtok=values["input_per_mtok"],
            output_per_mtok=values["output_per_mtok"],
        )
    return prices


def _parse_mcp_servers(raw: Any) -> dict[str, McpServerSpec]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("mcp_servers must be a table")
    servers: dict[str, McpServerSpec] = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("mcp_servers names must be non-empty strings")
        if not isinstance(entry, dict):
            raise ConfigError(f"mcp_servers.{name} must be a table")
        command = entry.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ConfigError(f"mcp_servers.{name}.command must be a non-empty string")
        raw_args = entry.get("args", [])
        if not isinstance(raw_args, list):
            raise ConfigError(f"mcp_servers.{name}.args must be an array of strings")
        args: list[str] = []
        for arg in raw_args:
            if not isinstance(arg, str):
                raise ConfigError(f"mcp_servers.{name}.args must be an array of strings")
            args.append(arg)
        raw_env = entry.get("env", {})
        if not isinstance(raw_env, dict):
            raise ConfigError(f"mcp_servers.{name}.env must be a table of strings")
        env: dict[str, str] = {}
        for env_key, env_value in raw_env.items():
            if not isinstance(env_key, str) or not isinstance(env_value, str):
                raise ConfigError(f"mcp_servers.{name}.env must be a table of strings")
            env[env_key] = env_value
        raw_timeout = entry.get("timeout_seconds", DEFAULT_MCP_TIMEOUT_SECONDS)
        if (
            isinstance(raw_timeout, bool)
            or not isinstance(raw_timeout, (int, float))
            or raw_timeout <= 0
        ):
            raise ConfigError(f"mcp_servers.{name}.timeout_seconds must be a positive number")
        servers[name] = McpServerSpec(
            name=name,
            command=command,
            args=tuple(args),
            env=env,
            timeout_seconds=float(raw_timeout),
        )
    return servers
