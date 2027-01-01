import os
from pathlib import Path
from typing import Any

import pytest

from mini_agent.provider_events import ProviderDone, TextDelta
from mini_ai.fake import FakeProvider
from mini_coding.cli import main
from mini_coding.config import (
    DEFAULT_BASE_URL,
    DEFAULT_COMPACT_THRESHOLD,
    DEFAULT_CONTEXT_LIMIT,
    DEFAULT_MAX_TURNS,
    DEFAULT_MODEL,
    DEFAULT_REQUEST_TIMEOUT,
    DEFAULT_RETRY_MAX_ATTEMPTS,
    ConfigError,
    Settings,
    load_settings,
)
from mini_coding.config_file import load_config_file

_ENV_KEYS = (
    "MINI_MODEL",
    "MINI_BASE_URL",
    "MINI_API_KEY",
    "OPENAI_API_KEY",
    "MINI_APPROVAL",
    "MINI_PARALLEL_TOOLS",
    "MINI_CONTEXT_LIMIT",
    "MINI_REQUEST_TIMEOUT",
    "MINI_PROVIDER",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "MINI_MAX_OUTPUT_TOKENS",
)


def _write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _capture_factory(captured: list[Settings]) -> Any:
    def create(settings: Settings) -> FakeProvider:
        captured.append(settings)
        return FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    return create


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
def test_permissive_config_file_logs_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    path = _write_config(tmp_path, 'model = "m"\n')
    os.chmod(path, 0o644)
    caplog.set_level(logging.WARNING)

    load_config_file(path)
    assert any("readable by other users" in record.getMessage() for record in caplog.records)

    caplog.clear()
    os.chmod(path, 0o600)
    load_config_file(path)
    assert not caplog.records


def test_missing_config_file_uses_defaults(tmp_path: Path) -> None:
    settings = load_settings(env={}, config_path=tmp_path / "missing.toml")

    assert settings.api_key == ""
    assert settings.base_url == DEFAULT_BASE_URL.rstrip("/")
    assert settings.model == DEFAULT_MODEL
    assert settings.max_turns == DEFAULT_MAX_TURNS
    assert settings.context_limit == DEFAULT_CONTEXT_LIMIT
    assert settings.compact_threshold == DEFAULT_COMPACT_THRESHOLD
    assert settings.compaction_enabled is True
    assert settings.retry_max_attempts == DEFAULT_RETRY_MAX_ATTEMPTS
    assert settings.request_timeout == DEFAULT_REQUEST_TIMEOUT
    assert settings.agents_md_enabled is True
    assert settings.approval_mode == "ask"
    assert settings.parallel_tool_calls is True
    assert settings.command_policy.is_empty
    assert settings.audit_log is True


def test_config_file_parses_policy_and_audit_log(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        "\n".join(
            [
                "audit_log = false",
                "[policy]",
                "deny_commands = ['rm\\s+-rf']",
                "allow_commands = ['^pytest\\b']",
            ]
        ),
    )

    settings = load_settings(env={}, config_path=path, workspace=tmp_path)

    assert settings.audit_log is False
    assert settings.command_policy.deny_commands == (r"rm\s+-rf",)
    assert settings.command_policy.allow_commands == (r"^pytest\b",)


def test_full_config_file_applies_all_fields(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        "\n".join(
            [
                'api_key = "sk-test"',
                'base_url = "https://example.com/v1/"',
                'model = "deepseek-chat"',
                "max_turns = 5",
                "context_limit = 64000",
                "compact_threshold = 0.5",
                "compaction_enabled = false",
                "retry_max_attempts = 2",
                "request_timeout = 30.5",
                "agents_md = false",
                'approval = "auto"',
                "parallel_tools = false",
            ]
        ),
    )

    settings = load_settings(env={}, config_path=path, workspace=tmp_path)

    assert settings.api_key == "sk-test"
    assert settings.base_url == "https://example.com/v1"
    assert settings.model == "deepseek-chat"
    assert settings.max_turns == 5
    assert settings.context_limit == 64000
    assert settings.compact_threshold == 0.5
    assert settings.compaction_enabled is False
    assert settings.retry_max_attempts == 2
    assert settings.request_timeout == 30.5
    assert settings.agents_md_enabled is False
    assert settings.approval_mode == "auto"
    assert settings.parallel_tool_calls is False


def test_explicit_and_env_override_config(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        "\n".join(
            [
                'api_key = "sk-config"',
                'base_url = "https://config.example/v1"',
                'model = "config-model"',
                "context_limit = 1000",
                'approval = "auto"',
                "parallel_tools = false",
            ]
        ),
    )
    env = {
        "MINI_API_KEY": "sk-env",
        "MINI_BASE_URL": "https://env.example/v1",
        "MINI_MODEL": "env-model",
        "MINI_CONTEXT_LIMIT": "2000",
        "MINI_APPROVAL": "readonly",
        "MINI_PARALLEL_TOOLS": "true",
    }

    from_env = load_settings(env=env, config_path=path, workspace=tmp_path)

    assert from_env.api_key == "sk-env"
    assert from_env.base_url == "https://env.example/v1"
    assert from_env.model == "env-model"
    assert from_env.context_limit == 2000
    assert from_env.approval_mode == "readonly"
    assert from_env.parallel_tool_calls is True

    explicit = load_settings(
        api_key="sk-explicit",
        base_url="https://explicit.example/v1",
        model="explicit-model",
        context_limit=3000,
        approval_mode="ask",
        parallel_tool_calls=False,
        env=env,
        config_path=path,
        workspace=tmp_path,
    )

    assert explicit.api_key == "sk-explicit"
    assert explicit.base_url == "https://explicit.example/v1"
    assert explicit.model == "explicit-model"
    assert explicit.context_limit == 3000
    assert explicit.approval_mode == "ask"
    assert explicit.parallel_tool_calls is False


def test_cli_uses_config_toml_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "mini-home"
    home.mkdir()
    (home / "config.toml").write_text('model = "from-config"\n', encoding="utf-8")
    _clear_env(monkeypatch)
    captured: list[Settings] = []

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "hi"],
        provider_factory=_capture_factory(captured),
    )
    capsys.readouterr()

    assert code == 0
    assert captured[0].model == "from-config"


def test_cli_respects_config_false_and_flags_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "mini-home"
    home.mkdir()
    config = home / "config.toml"
    config.write_text("agents_md = false\ncompaction_enabled = false\n", encoding="utf-8")
    _clear_env(monkeypatch)
    captured: list[Settings] = []

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "hi"],
        provider_factory=_capture_factory(captured),
    )
    capsys.readouterr()
    assert code == 0
    assert captured[0].agents_md_enabled is False
    assert captured[0].compaction_enabled is False

    config.write_text("agents_md = true\ncompaction_enabled = true\n", encoding="utf-8")
    captured.clear()
    code = main(
        [
            "--no-session",
            "--no-agents-md",
            "--no-compact",
            "--cwd",
            str(tmp_path),
            "hi",
        ],
        provider_factory=_capture_factory(captured),
    )
    capsys.readouterr()
    assert code == 0
    assert captured[0].agents_md_enabled is False
    assert captured[0].compaction_enabled is False


@pytest.mark.parametrize(
    "text",
    [
        "not = [valid",
        "unknown_key = 1",
        'max_turns = "many"',
        "max_turns = 0",
        "context_limit = -5",
        "compact_threshold = 0",
        "compact_threshold = 1.5",
        "compaction_enabled = 1",
        'approval = "sometimes"',
        "agents_md = 1",
        "parallel_tools = 1",
        '[mcp_servers.fake]\nargs = ["x"]',
        '[mcp_servers.fake]\ncommand = ""',
        '[mcp_servers.fake]\ncommand = "cmd"\ntimeout_seconds = 0',
        '[mcp_servers.fake]\ncommand = "cmd"\ntimeout_seconds = -1',
        '[mcp_servers.fake]\ncommand = "cmd"\nargs = [1]',
        '[mcp_servers.fake]\ncommand = "cmd"\nenv = { K = 1 }',
        "audit_log = 1",
        "request_timeout = 0",
        "request_timeout = -1",
        'request_timeout = "fast"',
        "request_timeout = true",
        "policy = 1",
        "[policy]\nunknown = 1",
        '[policy]\nallow_commands = "pytest"',
        "[policy]\ndeny_commands = [1]",
        "[policy]\ndeny_commands = ['(']",
        "[policy]\nallow_commands = ['']",
    ],
)
def test_invalid_config_file_raises_config_error(tmp_path: Path, text: str) -> None:
    path = _write_config(tmp_path, text)

    with pytest.raises(ConfigError):
        load_config_file(path)


def test_unknown_key_error_lists_the_key(tmp_path: Path) -> None:
    path = _write_config(tmp_path, "bogus_option = true\n")

    with pytest.raises(ConfigError, match="bogus_option"):
        load_config_file(path)


def test_request_timeout_env_overrides_config(tmp_path: Path) -> None:
    path = _write_config(tmp_path, "request_timeout = 30.5\n")

    from_env = load_settings(
        env={"MINI_REQUEST_TIMEOUT": "45"},
        config_path=path,
        workspace=tmp_path,
    )

    assert from_env.request_timeout == 45.0


@pytest.mark.parametrize("value", ["fast", "0", "-1"])
def test_invalid_request_timeout_env_raises(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError, match="MINI_REQUEST_TIMEOUT"):
        load_settings(
            env={"MINI_REQUEST_TIMEOUT": value},
            config_path=tmp_path / "missing.toml",
        )


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "off", "no"])
def test_parallel_tools_env_disables(tmp_path: Path, value: str) -> None:
    settings = load_settings(
        env={"MINI_PARALLEL_TOOLS": value},
        config_path=tmp_path / "missing.toml",
    )

    assert settings.parallel_tool_calls is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "on", "yes"])
def test_parallel_tools_env_enables(tmp_path: Path, value: str) -> None:
    settings = load_settings(
        env={"MINI_PARALLEL_TOOLS": value},
        config_path=tmp_path / "missing.toml",
    )

    assert settings.parallel_tool_calls is True
