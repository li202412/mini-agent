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
    "MINI_PROVIDER",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "MINI_MAX_OUTPUT_TOKENS",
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
    assert result.stdout.strip() == f"minicoding {__version__}"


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


class _AnthropicMockHandler(BaseHTTPRequestHandler):
    bodies: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).bodies.append(body)
        assert self.path == "/v1/messages"
        assert self.headers.get("anthropic-version") == "2023-06-01"
        assert self.headers.get("x-api-key")
        if len(type(self).bodies) == 1:
            partial = json.dumps({"path": "anthropic_out.txt", "content": "anthropic ok"})
            payloads = [
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_e2e",
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "usage": {"input_tokens": 12, "output_tokens": 1},
                    },
                },
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {
                        "type": "tool_use",
                        "id": "toolu_e2e",
                        "name": "write",
                        "input": {},
                    },
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "input_json_delta", "partial_json": partial},
                },
                {"type": "content_block_stop", "index": 0},
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                    "usage": {"output_tokens": 30},
                },
                {"type": "message_stop"},
            ]
        else:
            payloads = [
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_e2e_2",
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "usage": {"input_tokens": 20, "output_tokens": 1},
                    },
                },
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "anthropic final"},
                },
                {"type": "content_block_stop", "index": 0},
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 4},
                },
                {"type": "message_stop"},
            ]
        raw = "".join(f"data: {json.dumps(p)}\n\n" for p in payloads).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: Any) -> None:
        return


def test_cli_anthropic_provider_runs_tool_loop_end_to_end(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    _AnthropicMockHandler.bodies = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _AnthropicMockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = cast("tuple[str, int]", server.server_address)
        base_url = f"http://{address[0]}:{address[1]}"
        result = _run(
            [
                "--provider",
                "anthropic",
                "--base-url",
                base_url,
                "--no-session",
                "--yolo",
                "--cwd",
                str(work),
                "write the file",
            ],
            env=_env(tmp_path / "home"),
            cwd=work,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert result.returncode == 0, result.stderr
    assert "anthropic final" in result.stdout
    assert (work / "anthropic_out.txt").read_text(encoding="utf-8") == "anthropic ok"
    assert len(_AnthropicMockHandler.bodies) == 2
    second_messages = _AnthropicMockHandler.bodies[1]["messages"]
    tool_blocks = [
        block
        for message in second_messages
        if isinstance(message.get("content"), list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]
    assert len(tool_blocks) == 1
    assert tool_blocks[0]["tool_use_id"] == "toolu_e2e"
