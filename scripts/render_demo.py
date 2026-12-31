"""Render ``docs/demo.svg`` from a real CLI run against a local mock model.

The transcript is produced by launching ``python -m mini_coding`` as a
subprocess and pointing it at a tiny OpenAI-compatible SSE server that lives
in this script -- no network or API key is used. Run with::

    uv run python scripts/render_demo.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from xml.sax.saxutils import escape

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "docs" / "demo.svg"
PROMPT = "创建 greet.py 定义 greet(name)，写一行代码调用它并运行验证"

GREET_SOURCE = 'def greet(name):\n    return f"hi, {name}!"\n'
VERIFY_COMMAND = "python -c \"from greet import greet; print(greet('mini'))\""

# One scripted model response per HTTP request: (chunks, finish_reason, usage).
SCRIPT: list[tuple[list[dict[str, Any]], str, dict[str, int]]] = [
    (
        [
            {
                "index": 0,
                "id": "call_write",
                "function": {
                    "name": "write",
                    "arguments": json.dumps({"path": "greet.py", "content": GREET_SOURCE}),
                },
            }
        ],
        "tool_calls",
        {"prompt_tokens": 812, "completion_tokens": 46},
    ),
    (
        [
            {
                "index": 0,
                "id": "call_bash",
                "function": {
                    "name": "bash",
                    "arguments": json.dumps({"command": VERIFY_COMMAND}),
                },
            }
        ],
        "tool_calls",
        {"prompt_tokens": 921, "completion_tokens": 33},
    ),
    (
        [],
        "stop",
        {"prompt_tokens": 1004, "completion_tokens": 24},
    ),
]
FINAL_TEXT = "已创建 greet.py 定义 greet(name)，并运行验证输出 hi, mini!。"

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class _MockHandler(BaseHTTPRequestHandler):
    requests_seen = 0

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        index = min(_MockHandler.requests_seen, len(SCRIPT) - 1)
        _MockHandler.requests_seen += 1
        tool_calls, finish_reason, usage = SCRIPT[index]

        chunks: list[dict[str, Any]] = []
        if index == len(SCRIPT) - 1:
            chunks.append({"choices": [{"delta": {"content": FINAL_TEXT}, "finish_reason": None}]})
        elif tool_calls:
            chunks.append(
                {"choices": [{"delta": {"tool_calls": tool_calls}, "finish_reason": None}]}
            )
        chunks.append(
            {
                "choices": [{"delta": {}, "finish_reason": finish_reason}],
                "usage": usage,
            }
        )
        body = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
        body += "data: [DONE]\n\n"
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        return


def _run_transcript() -> str:
    _MockHandler.requests_seen = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = cast("tuple[str, int]", server.server_address)
    base_url = f"http://{address[0]}:{address[1]}/v1"
    try:
        with (
            tempfile.TemporaryDirectory(prefix="mini-demo-") as tmp,
            tempfile.TemporaryDirectory(prefix="mini-demo-home-") as home,
        ):
            workspace = Path(tmp)
            env = dict(os.environ)
            for key in ("OPENAI_API_KEY", "MINI_REQUEST_TIMEOUT", "MINI_APPROVAL"):
                env.pop(key, None)
            env.update(
                {
                    "MINI_API_KEY": "demo",
                    "MINI_BASE_URL": base_url,
                    "MINI_MODEL": "mock-model",
                    "MINI_HOME": home,
                    "MINI_APPROVAL": "auto",
                    "NO_COLOR": "1",
                    "COLUMNS": "120",
                    "PYTHONUTF8": "1",
                    "PYTHONIOENCODING": "utf-8",
                }
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "mini_coding",
                    "--no-session",
                    "--cwd",
                    str(workspace),
                    PROMPT,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=workspace,
                env=env,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                raise SystemExit(f"demo CLI run failed ({result.returncode}): {result.stderr}")
            return _ANSI.sub("", result.stdout).rstrip()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _render_svg(transcript: str) -> str:
    lines = [f'$ mini "{PROMPT}"', ""]
    lines.extend(transcript.splitlines())
    width = 960
    line_height = 23
    top = 46
    height = top + len(lines) * line_height + 22
    body: list[str] = []
    for index, line in enumerate(lines):
        y = top + 16 + index * line_height
        color = "#7ee787" if line.startswith("$ ") else "#c9d1d9"
        weight = "600" if line.startswith("$ ") else "400"
        body.append(
            f'<text x="24" y="{y}" fill="{color}" font-weight="{weight}">'
            f"{escape(line) or ' '}</text>"
        )
    content = "\n  ".join(body)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" \
viewBox="0 0 {width} {height}" role="img" aria-label="mini-agent terminal demo">
  <defs>
    <style>
      text {{ font-family: "JetBrains Mono", "Cascadia Mono", Consolas, "Courier New", monospace;
             font-size: 14px; white-space: pre; }}
    </style>
  </defs>
  <rect width="{width}" height="{height}" rx="12" fill="#0d1117"/>
  <rect width="{width}" height="34" rx="12" fill="#161b22"/>
  <rect y="22" width="{width}" height="12" fill="#161b22"/>
  <circle cx="20" cy="17" r="6" fill="#ff5f56"/>
  <circle cx="40" cy="17" r="6" fill="#ffbd2e"/>
  <circle cx="60" cy="17" r="6" fill="#27c93f"/>
  <text x="{width // 2 - 105}" y="22" fill="#8b949e">mini-agent &#183; local mock model</text>
  <rect x="12" y="34" width="{width - 24}" height="{height - 46}" rx="8" fill="#0d1117"/>
  {content}
</svg>
"""


def main() -> None:
    transcript = _run_transcript()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(_render_svg(transcript), encoding="utf-8", newline="\n")
    print(transcript)
    print(f"\nwrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        main()
