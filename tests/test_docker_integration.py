"""Opt-in integration tests that run against a real Docker daemon.

Skipped unless ``MINI_TEST_DOCKER=1`` and a ``docker`` executable is on PATH.
Set ``MINI_TEST_DOCKER_IMAGE`` to an image that contains ``/bin/sh`` (it must
also be usable with the default entrypoint; the project default is
``python:3.12-alpine``).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path

import pytest

from mini_coding.sandbox import DEFAULT_SANDBOX_IMAGE, DockerBackend, docker_available

pytestmark = pytest.mark.skipif(
    os.environ.get("MINI_TEST_DOCKER") != "1" or not docker_available(),
    reason="set MINI_TEST_DOCKER=1 and start Docker to run real-container tests",
)
IMAGE = os.environ.get("MINI_TEST_DOCKER_IMAGE", DEFAULT_SANDBOX_IMAGE)


def _leftover_sandbox_containers() -> list[str]:
    completed = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=mini-sandbox-", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


async def test_docker_backend_limits_network_and_writes_workspace(tmp_path: Path) -> None:
    backend = DockerBackend(IMAGE)
    probe = (
        "printf data > inside.txt; "
        "echo hello-from-sandbox; "
        "echo mem=$(cat /sys/fs/cgroup/memory.max 2>/dev/null); "
        "echo net=$(ls /sys/class/net | tr '\\n' ',')"
    )

    result = await backend.run(probe, workspace=tmp_path, timeout=60)

    assert result.exit_code == 0, result.output
    assert "hello-from-sandbox" in result.output
    assert "mem=536870912" in result.output
    assert "net=lo," in result.output
    assert (tmp_path / "inside.txt").read_text(encoding="utf-8") == "data"


async def test_docker_backend_propagates_exit_code(tmp_path: Path) -> None:
    result = await DockerBackend(IMAGE).run("exit 7", workspace=tmp_path, timeout=30)

    assert result.exit_code == 7
    assert result.timed_out is False


async def test_docker_backend_timeout_kills_container(tmp_path: Path) -> None:
    backend = DockerBackend(IMAGE)
    started = time.monotonic()

    result = await backend.run("sleep 30", workspace=tmp_path, timeout=2)

    assert result.timed_out is True
    assert time.monotonic() - started < 20
    assert _leftover_sandbox_containers() == []


async def test_docker_backend_cancel_kills_container(tmp_path: Path) -> None:
    backend = DockerBackend(IMAGE)
    task = asyncio.create_task(backend.run("sleep 30", workspace=tmp_path, timeout=30))
    await asyncio.sleep(1.5)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _leftover_sandbox_containers() == []
