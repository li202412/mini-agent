"""Tests for execution backends: local shell and Docker sandbox."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from mini_agent.cancel import CancelToken
from mini_agent.tools import ToolContext
from mini_coding import sandbox as sandbox_module
from mini_coding.cli import main
from mini_coding.config import ConfigError, Settings, load_settings
from mini_coding.sandbox import (
    DEFAULT_SANDBOX_IMAGE,
    DockerBackend,
    LocalBackend,
    make_backend,
)
from mini_coding.tools import BashTool, create_coding_tools


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, cancel=CancelToken())


def test_make_backend_selects_mode() -> None:
    assert isinstance(make_backend("local"), LocalBackend)
    docker = make_backend("docker", image="alpine:3")
    assert isinstance(docker, DockerBackend)
    assert docker.image == "alpine:3"
    with pytest.raises(ValueError, match="unknown sandbox mode"):
        make_backend("bubblewrap")


def test_docker_backend_rejects_empty_image() -> None:
    with pytest.raises(ValueError, match="sandbox image"):
        DockerBackend("  ")


def test_docker_build_args_locks_down_container(tmp_path: Path) -> None:
    backend = DockerBackend("python:3.12-alpine")
    args = backend.build_args("echo hi", tmp_path, "mini-sandbox-abc")

    assert args[:3] == ["run", "--rm", "--name"]
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--memory") + 1] == "512m"
    assert args[args.index("--cpus") + 1] == "1"
    assert args[args.index("--pids-limit") + 1] == "256"
    assert args[args.index("--security-opt") + 1] == "no-new-privileges"
    mount = args[args.index("-v") + 1]
    assert mount.endswith(":/workspace")
    assert args[args.index("-w") + 1] == "/workspace"
    assert args[-4:] == ["python:3.12-alpine", "/bin/sh", "-c", "echo hi"]


def test_docker_tool_description_names_sandbox() -> None:
    tools = create_coding_tools(sandbox="docker", sandbox_image="alpine:3")
    bash = tools.get("bash")
    assert bash is not None
    assert "Docker sandbox" in bash.description
    assert "alpine:3" in bash.description


def test_local_tool_description_keeps_shell_name() -> None:
    tools = create_coding_tools()
    bash = tools.get("bash")
    assert bash is not None
    assert "Run a shell command" in bash.description


class _FakeProcess:
    """Minimal asyncio subprocess stand-in for DockerBackend tests."""

    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int | None = 0,
        delay: float = 0.0,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self._delay = delay
        self.pid = 4242
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode or 0


def _install_fake_docker(
    monkeypatch: pytest.MonkeyPatch, process: _FakeProcess
) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> _FakeProcess:
        calls.append(tuple(str(arg) for arg in args))
        if len(args) >= 2 and args[1] == "kill":
            return _FakeProcess()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(sandbox_module, "docker_available", lambda: True)
    return calls


async def test_docker_run_returns_output_and_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _install_fake_docker(
        monkeypatch, _FakeProcess(stdout=b"hi\n", stderr=b"warn", returncode=2)
    )

    result = await DockerBackend("alpine:3").run("echo hi", workspace=tmp_path, timeout=5)

    assert result.timed_out is False
    assert result.exit_code == 2
    assert result.output == "hi\n\nwarn"
    assert calls[0][:3] == ("docker", "run", "--rm")
    assert calls[0][-4:] == ("alpine:3", "/bin/sh", "-c", "echo hi")


async def test_docker_run_timeout_kills_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _install_fake_docker(monkeypatch, _FakeProcess(delay=5.0))

    result = await DockerBackend("alpine:3").run("sleep 99", workspace=tmp_path, timeout=0.01)

    assert result.timed_out is True
    assert any(call[:2] == ("docker", "kill") for call in calls)


async def test_docker_run_cancel_kills_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _install_fake_docker(monkeypatch, _FakeProcess(delay=5.0))
    task = asyncio.create_task(
        DockerBackend("alpine:3").run("sleep 99", workspace=tmp_path, timeout=30)
    )
    await asyncio.sleep(0.05)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert any(call[:2] == ("docker", "kill") for call in calls)


async def test_docker_run_without_docker_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_module, "docker_available", lambda: False)

    result = await DockerBackend("alpine:3").run("echo hi", workspace=tmp_path, timeout=5)

    assert result.exit_code == 127
    assert "docker executable not found" in result.output


async def test_bash_tool_reports_docker_missing_as_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_module, "docker_available", lambda: False)
    tool = BashTool(backend=DockerBackend("alpine:3"))

    result = await tool.run({"command": "echo hi"}, _ctx(tmp_path))

    assert result.is_error
    assert "[exit code 127]" in result.content
    assert "docker executable not found" in result.content


def test_settings_sandbox_defaults_and_validation(tmp_path: Path) -> None:
    settings = load_settings(env={}, config_path=tmp_path / "missing.toml")
    assert settings.sandbox == "local"
    assert settings.sandbox_image == DEFAULT_SANDBOX_IMAGE

    env_settings = load_settings(env={"MINI_SANDBOX": "docker"})
    assert env_settings.sandbox == "docker"

    with pytest.raises(ConfigError, match="invalid MINI_SANDBOX"):
        load_settings(env={"MINI_SANDBOX": "bubblewrap"})
    with pytest.raises(ConfigError, match="invalid sandbox"):
        Settings(sandbox="bubblewrap")
    with pytest.raises(ConfigError, match="sandbox_image"):
        Settings(sandbox_image="  ")


def test_config_file_sandbox_keys(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('sandbox = "docker"\nsandbox_image = "alpine:3"\n', encoding="utf-8")

    settings = load_settings(env={}, config_path=config)

    assert settings.sandbox == "docker"
    assert settings.sandbox_image == "alpine:3"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('sandbox = "chroot"\n', "sandbox must be one of"),
        ("sandbox = 1\n", "sandbox must be one of"),
        ('sandbox_image = ""\n', "sandbox_image must be a non-empty string"),
        ("sandbox_image = 3\n", "sandbox_image must be a non-empty string"),
    ],
)
def test_config_file_rejects_bad_sandbox(tmp_path: Path, content: str, message: str) -> None:
    config = tmp_path / "config.toml"
    config.write_text(content, encoding="utf-8")

    with pytest.raises(ConfigError, match=message):
        load_settings(env={}, config_path=config)


@pytest.mark.parametrize(
    ("available", "status", "detail"),
    [
        (True, "ok", "docker image=alpine:3"),
        (False, "fail", "docker executable was not found"),
    ],
)
def test_doctor_reports_docker_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    available: bool,
    status: str,
    detail: str,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = tmp_path / "config.toml"
    config.write_text(
        'api_key = "k"\nsandbox = "docker"\nsandbox_image = "alpine:3"\n', encoding="utf-8"
    )
    monkeypatch.setattr("mini_coding.cli.docker_available", lambda: available)

    code = main(["doctor", "--json", "--cwd", str(workspace), "--config", str(config)])

    payload = json.loads(capsys.readouterr().out)
    checks = {check["name"]: check for check in payload["checks"]}
    assert checks["sandbox"]["status"] == status
    assert detail in checks["sandbox"]["detail"]
    assert code == (0 if available else 1)


def test_doctor_default_sandbox_is_local_ok(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()

    code = main(["doctor", "--json", "--cwd", str(workspace)])

    payload = json.loads(capsys.readouterr().out)
    checks = {check["name"]: check for check in payload["checks"]}
    assert code == 0
    assert checks["sandbox"]["status"] == "ok"
    assert "local shell" in checks["sandbox"]["detail"]


def test_cli_sandbox_flag_reaches_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, Any] = {}

    def fake_load_settings(**kwargs: Any) -> Settings:
        captured.update(kwargs)
        raise ConfigError("stop after capturing")

    import mini_coding.cli as cli_module

    monkeypatch.setattr(cli_module, "load_settings", fake_load_settings)

    code = main(["--sandbox", "docker", "--no-session", "hi"])

    assert code == 2
    assert captured["sandbox"] == "docker"
