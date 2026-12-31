"""End-to-end tests that launch the real CLI in a subprocess."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from mini_agent import __version__

_CLEARED_ENV_KEYS = (
    "OPENAI_API_KEY",
    "MINI_API_KEY",
    "MINI_BASE_URL",
    "MINI_MODEL",
    "MINI_APPROVAL",
    "MINI_PARALLEL_TOOLS",
    "MINI_CONTEXT_LIMIT",
    "MINI_REQUEST_TIMEOUT",
)


class _MockHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        chunks: list[dict[str, Any]] = [
            {"choices": [{"delta": {"content": "hello from mock"}, "finish_reason": None}]},
            {
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4},
            },
        ]
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        body += "data: [DONE]\n\n"
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        return


@contextmanager
def _mock_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = cast("tuple[str, int]", server.server_address)
        yield f"http://{address[0]}:{address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _env(home: Path, *, api_key: str | None = "test") -> dict[str, str]:
    env = dict(os.environ)
    for key in _CLEARED_ENV_KEYS:
        env.pop(key, None)
    env["MINI_HOME"] = str(home)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if api_key is not None:
        env["MINI_API_KEY"] = api_key
    return env


def _run(args: list[str], *, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mini_coding", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=cwd,
        timeout=30,
        check=False,
    )


def test_cli_version(tmp_path: Path) -> None:
    result = _run(["--version"], env=_env(tmp_path / "home"), cwd=tmp_path)

    assert result.returncode == 0
    assert result.stdout.strip() == f"mini-agent {__version__}"


def test_cli_one_shot_against_mock_server(tmp_path: Path) -> None:
    home = tmp_path / "home"
    with _mock_server() as base_url:
        result = _run(
            [
                "--base-url",
                base_url,
                "--no-session",
                "--yolo",
                "--cwd",
                str(tmp_path),
                "hi",
            ],
            env=_env(home),
            cwd=tmp_path,
        )

    assert result.returncode == 0, result.stderr
    assert "hello from mock" in result.stdout


def test_cli_missing_api_key(tmp_path: Path) -> None:
    result = _run(
        ["--no-session", "--cwd", str(tmp_path), "hi"],
        env=_env(tmp_path / "home", api_key=None),
        cwd=tmp_path,
    )

    assert result.returncode == 2
    assert "missing API key" in result.stdout + result.stderr


def test_cli_sessions_prune(tmp_path: Path) -> None:
    home = tmp_path / "home"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    for index in range(3):
        (sessions / f"2026010{index}-000000-aaaaaa.jsonl").write_text("", encoding="utf-8")

    result = _run(["sessions", "--prune", "--keep", "1"], env=_env(home), cwd=tmp_path)

    assert result.returncode == 0
    assert "deleted 2" in result.stdout
    assert len(list(sessions.glob("*.jsonl"))) == 1
