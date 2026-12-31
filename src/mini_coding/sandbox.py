"""Shell selection and execution backends for the ``bash`` tool.

``LocalBackend`` runs commands directly in the workspace shell. ``DockerBackend``
runs each command in a throwaway container with the workspace mounted at
``/workspace`` and networking disabled. Both expose the same ``ExecBackend``
protocol so ``BashTool`` does not care where a command runs.
"""

from __future__ import annotations

import asyncio
import locale
import os
import platform
import shutil as shutil
import signal
import uuid
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SANDBOX_MODES = ("local", "docker")
DEFAULT_SANDBOX = "local"
DEFAULT_SANDBOX_IMAGE = "python:3.12-alpine"
DOCKER_CONTAINER_PREFIX = "mini-sandbox-"

POWERSHELL_PRELUDE = (
    "$global:LASTEXITCODE = 0; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8"
)
POWERSHELL_EPILOGUE = (
    "$ok = $?; if ($LASTEXITCODE) { exit $LASTEXITCODE } elseif (-not $ok) { exit 1 }"
)


@dataclass(frozen=True, slots=True)
class ShellSpec:
    """How to launch a shell command on the current platform."""

    executable: str
    args: tuple[str, ...]
    description: str
    powershell: bool = False


def resolve_shell(platform_name: str | None = None) -> ShellSpec:
    """Pick the shell used by local execution: PowerShell on Windows, /bin/sh elsewhere."""
    name = platform.system() if platform_name is None else platform_name
    if name == "Windows":
        for candidate, label in (
            ("pwsh", "PowerShell 7 (pwsh)"),
            ("powershell", "Windows PowerShell"),
        ):
            path = shutil.which(candidate)
            if path:
                return ShellSpec(
                    executable=path,
                    args=("-NoLogo", "-NoProfile", "-NonInteractive", "-Command"),
                    description=label,
                    powershell=True,
                )
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        return ShellSpec(executable=comspec, args=("/d", "/c"), description="cmd.exe")
    return ShellSpec(executable="/bin/sh", args=("-c",), description="/bin/sh")


def build_shell_command(command: str, shell: ShellSpec) -> str:
    """Prepare a command string for the resolved local shell."""
    if not shell.powershell:
        return command
    normalized = command.strip()
    if normalized.startswith(('"', "'")):
        # PowerShell 把行首带引号的命令当成表达式，需要 & 调用运算符
        normalized = f"& {normalized}"
    return f"{POWERSHELL_PRELUDE}\n{normalized}\n{POWERSHELL_EPILOGUE}"


def decode_output(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def docker_available() -> bool:
    """Whether a ``docker`` executable is on PATH (daemon state is not probed)."""
    return shutil.which("docker") is not None


@dataclass(frozen=True, slots=True)
class ExecResult:
    """Raw outcome of one backend command run."""

    output: str = ""
    exit_code: int | None = 0
    timed_out: bool = False


class ExecBackend:
    """Protocol-like base class for shells that can execute bash commands."""

    name = "local"
    description = "local shell"

    async def run(self, command: str, *, workspace: Path, timeout: float) -> ExecResult:
        raise NotImplementedError


class LocalBackend(ExecBackend):
    """Run commands directly with the platform shell inside ``workspace``."""

    name = "local"

    def __init__(self) -> None:
        self.description = resolve_shell().description

    async def run(self, command: str, *, workspace: Path, timeout: float) -> ExecResult:
        shell = resolve_shell()
        spawn_kwargs: dict[str, Any] = {}
        if platform.system() != "Windows":
            spawn_kwargs["start_new_session"] = True
        process = await asyncio.create_subprocess_exec(
            shell.executable,
            *shell.args,
            build_shell_command(command, shell),
            cwd=workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **spawn_kwargs,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError:
            await terminate_process(process)
            return ExecResult(output="", exit_code=None, timed_out=True)
        except asyncio.CancelledError:
            await terminate_process(process)
            raise
        return ExecResult(output=_combine_output(stdout, stderr), exit_code=process.returncode)


class DockerBackend(ExecBackend):
    """Run each command in a throwaway, network-less container.

    The workspace is mounted read-write at ``/workspace``; everything outside
    it is the container's own filesystem and disappears with ``--rm``.
    """

    name = "docker"

    def __init__(
        self,
        image: str = DEFAULT_SANDBOX_IMAGE,
        *,
        network: str = "none",
        memory: str = "512m",
        cpus: str = "1",
        pids_limit: int = 256,
    ) -> None:
        if not image.strip():
            raise ValueError("sandbox image must not be empty")
        self.image = image
        self.network = network
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.description = f"Docker sandbox (image={image}, network={network})"

    def build_args(self, command: str, workspace: Path, container_name: str) -> list[str]:
        """Return the ``docker`` argv (without the ``docker`` executable itself)."""
        mount = f"{workspace.resolve()}:/workspace"
        return [
            "run",
            "--rm",
            "--name",
            container_name,
            "--network",
            self.network,
            "--memory",
            self.memory,
            "--cpus",
            self.cpus,
            "--pids-limit",
            str(self.pids_limit),
            "--security-opt",
            "no-new-privileges",
            "-v",
            mount,
            "-w",
            "/workspace",
            self.image,
            "/bin/sh",
            "-c",
            command,
        ]

    async def run(self, command: str, *, workspace: Path, timeout: float) -> ExecResult:
        if not docker_available():
            return ExecResult(
                output='docker executable not found; install Docker or set sandbox = "local"',
                exit_code=127,
            )
        container_name = f"{DOCKER_CONTAINER_PREFIX}{uuid.uuid4().hex[:12]}"
        process = await asyncio.create_subprocess_exec(
            "docker",
            *self.build_args(command, workspace, container_name),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError:
            await _stop_container(container_name, process)
            return ExecResult(output="", exit_code=None, timed_out=True)
        except asyncio.CancelledError:
            await _stop_container(container_name, process)
            raise
        return ExecResult(output=_combine_output(stdout, stderr), exit_code=process.returncode)


def make_backend(sandbox: str, *, image: str = DEFAULT_SANDBOX_IMAGE) -> ExecBackend:
    """Build the execution backend for a ``sandbox`` mode."""
    if sandbox == "local":
        return LocalBackend()
    if sandbox == "docker":
        return DockerBackend(image)
    raise ValueError(f"unknown sandbox mode: {sandbox!r} (expected local or docker)")


def _combine_output(stdout: bytes, stderr: bytes) -> str:
    output = decode_output(stdout)
    error_output = decode_output(stderr)
    return output + (("\n" + error_output) if error_output else "")


async def _stop_container(container_name: str, process: asyncio.subprocess.Process) -> None:
    """Ask Docker to kill the container, then reap the local client."""
    with suppress(Exception):
        killer = await asyncio.create_subprocess_exec(
            "docker",
            "kill",
            container_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        with suppress(TimeoutError, Exception):
            await asyncio.wait_for(killer.wait(), timeout=10)
    await terminate_process(process)


async def terminate_process(process: asyncio.subprocess.Process) -> None:
    """Forcefully stop a subprocess tree (taskkill on Windows, process group elsewhere)."""
    if platform.system() == "Windows":
        with suppress(Exception):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    else:
        killpg = getattr(os, "killpg", None)
        getpgid = getattr(os, "getpgid", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if killpg is not None and getpgid is not None and sigkill is not None:
            with suppress(ProcessLookupError, PermissionError):
                killpg(getpgid(process.pid), sigkill)
    with suppress(ProcessLookupError):
        process.kill()
    with suppress(Exception):
        await process.wait()


__all__: Sequence[str] = (
    "DEFAULT_SANDBOX",
    "DEFAULT_SANDBOX_IMAGE",
    "SANDBOX_MODES",
    "DockerBackend",
    "ExecBackend",
    "ExecResult",
    "LocalBackend",
    "ShellSpec",
    "build_shell_command",
    "decode_output",
    "docker_available",
    "make_backend",
    "resolve_shell",
    "terminate_process",
)
