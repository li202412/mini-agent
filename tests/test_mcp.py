import asyncio
import io
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console

from mini_agent.cancel import CancelToken
from mini_agent.events import ToolStarted
from mini_agent.messages import ToolCall
from mini_agent.tools import ToolContext
from mini_ai.fake import FakeProvider
from mini_coding.commands import default_commands
from mini_coding.config import Settings
from mini_coding.mcp import (
    McpClient,
    McpError,
    McpServerConfig,
    McpTool,
    connect_mcp_tools,
    discover_mcp_servers,
)
from mini_coding.render import Renderer
from mini_coding.session import CodingSession

SERVER_SCRIPT = """
import json
import sys


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()


while True:
    line = sys.stdin.readline()
    if not line:
        break
    line = line.strip()
    if not line:
        continue
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "hi"}})
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "0.1"},
            },
        })
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "tools": [
                    {
                        "name": "echo",
                        "description": "Echo text",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                            "required": ["text"],
                        },
                    },
                    {
                        "name": "fail",
                        "description": "Always fails",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                ]
            },
        })
    elif method == "tools/call":
        params = message.get("params", {})
        name = params.get("name")
        arguments = params.get("arguments", {})
        if name == "echo":
            text = "echo: " + str(arguments.get("text", ""))
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": text}]},
            })
        elif name == "fail":
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": "boom"}], "isError": True},
            })
        elif name == "hang":
            sys.stderr.write("boom from stderr\\n")
            sys.stderr.flush()
        else:
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": "unknown tool"},
            })
    elif request_id is not None:
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "unknown method"},
        })
"""


def _write_server(tmp_path: Path) -> Path:
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(SERVER_SCRIPT, encoding="utf-8")
    return script


def _server_config(tmp_path: Path, name: str = "fake") -> McpServerConfig:
    return McpServerConfig(
        name=name,
        command=sys.executable,
        args=(str(_write_server(tmp_path)),),
    )


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, approval_mode="auto", **overrides)


def test_discover_mcp_servers_merges_user_and_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    home.mkdir()
    (home / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "user": {"command": "user-cmd", "args": ["-a"]},
                    "shared": {"command": "user-shared", "env": {"K": "V"}},
                    "broken": {"args": ["x"]},
                    "weird": "nope",
                }
            }
        ),
        encoding="utf-8",
    )
    (workspace / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "shared": {"command": "project-shared"},
                    "project": {"command": "project-cmd", "args": ["p"]},
                }
            }
        ),
        encoding="utf-8",
    )

    trusted = discover_mcp_servers(workspace, include_project=True)
    assert list(trusted) == ["project", "shared", "user"]
    assert trusted["shared"].command == "project-shared"
    assert trusted["user"].args == ("-a",)
    assert trusted["project"].args == ("p",)

    user_only = discover_mcp_servers(workspace, include_project=False)
    assert list(user_only) == ["shared", "user"]
    assert user_only["shared"].command == "user-shared"
    assert user_only["shared"].env == {"K": "V"}


def test_discover_mcp_servers_ignores_invalid_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (home / "mcp.json").write_text("{not json", encoding="utf-8")
    caplog.set_level(logging.WARNING)

    assert discover_mcp_servers(tmp_path) == {}
    assert any("failed to load MCP config" in record.getMessage() for record in caplog.records)

    caplog.clear()
    (home / "mcp.json").write_text(json.dumps({"servers": {}}), encoding="utf-8")
    assert discover_mcp_servers(tmp_path) == {}
    assert any("mcpServers" in record.getMessage() for record in caplog.records)


def test_discover_mcp_servers_merges_config_toml_and_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (home / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "shared": {"command": "json-shared"},
                    "user": {"command": "user-cmd"},
                }
            }
        ),
        encoding="utf-8",
    )
    (home / "config.toml").write_text(
        "\n".join(
            [
                "[mcp_servers.shared]",
                'command = "toml-shared"',
                "",
                "[mcp_servers.toml_only]",
                'command = "toml-cmd"',
                'args = ["-t"]',
                'env = { KEY = "VAL" }',
                "timeout_seconds = 12.5",
            ]
        ),
        encoding="utf-8",
    )
    (workspace / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "shared": {"command": "project-shared"},
                    "project": {"command": "project-cmd", "timeout_seconds": 5},
                }
            }
        ),
        encoding="utf-8",
    )

    user_only = discover_mcp_servers(workspace, include_project=False)
    assert list(user_only) == ["shared", "toml_only", "user"]
    assert user_only["shared"].command == "toml-shared"
    assert user_only["user"].command == "user-cmd"
    assert user_only["toml_only"].args == ("-t",)
    assert user_only["toml_only"].env == {"KEY": "VAL"}
    assert user_only["toml_only"].timeout_seconds == 12.5

    trusted = discover_mcp_servers(workspace, include_project=True)
    assert list(trusted) == ["project", "shared", "toml_only", "user"]
    assert trusted["shared"].command == "project-shared"
    assert trusted["project"].timeout_seconds == 5.0


async def test_connect_mcp_tools_reads_config_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    script = _write_server(tmp_path)
    (home / "config.toml").write_text(
        "\n".join(
            [
                "[mcp_servers.fake]",
                f"command = '{sys.executable}'",
                f"args = ['{script}']",
                "timeout_seconds = 15",
            ]
        ),
        encoding="utf-8",
    )

    tools, clients = await connect_mcp_tools(tmp_path, include_project=False)
    try:
        assert [tool.name for tool in tools] == ["mcp__fake__echo", "mcp__fake__fail"]
        assert len(clients) == 1
        assert clients[0].timeout == 15.0
    finally:
        for client in clients:
            await client.close()


async def test_mcp_client_lists_and_calls_tools(tmp_path: Path) -> None:
    client = McpClient(_server_config(tmp_path))
    await client.start()
    try:
        info = await client.initialize()
        assert info["protocolVersion"] == "2024-11-05"

        tools = await client.list_tools()
        assert [tool["name"] for tool in tools] == ["echo", "fail"]

        result = await client.call_tool("echo", {"text": "hi"})
        assert result["content"] == [{"type": "text", "text": "echo: hi"}]

        with pytest.raises(McpError, match="unknown tool"):
            await client.call_tool("missing", {})
    finally:
        await client.close()


async def test_mcp_tool_adapter_returns_text_and_errors(tmp_path: Path) -> None:
    client = McpClient(_server_config(tmp_path))
    await client.start()
    try:
        await client.initialize()
        definitions = {tool["name"]: tool for tool in await client.list_tools()}
        ctx = ToolContext(workspace=tmp_path, cancel=CancelToken())

        echo = McpTool(client, "fake", definitions["echo"])
        assert echo.name == "mcp__fake__echo"
        assert echo.description == "Echo text"
        assert echo.parameters["required"] == ["text"]
        result = await echo.run({"text": "hi"}, ctx)
        assert not result.is_error
        assert result.content == "echo: hi"

        fail = McpTool(client, "fake", definitions["fail"])
        failed = await fail.run({}, ctx)
        assert failed.is_error
        assert failed.content == "boom"

        missing = McpTool(client, "fake", {"name": "missing"})
        errored = await missing.run({}, ctx)
        assert errored.is_error
        assert "unknown tool" in errored.content
    finally:
        await client.close()


async def test_mcp_client_timeout_includes_stderr_summary(tmp_path: Path) -> None:
    config = McpServerConfig(
        name="fake",
        command=sys.executable,
        args=(str(_write_server(tmp_path)),),
        timeout_seconds=0.2,
    )
    client = McpClient(config)
    await client.start()
    try:
        await client.initialize()
        with pytest.raises(McpError) as excinfo:
            await client.call_tool("hang", {})
    finally:
        await client.close()

    message = str(excinfo.value)
    assert "timed out" in message
    assert "boom from stderr" in message
    assert client._process is None
    await client.close()


async def test_mcp_tool_truncates_large_output(tmp_path: Path) -> None:
    class StubClient:
        def __init__(self, text: str, *, is_error: bool = False) -> None:
            self.text = text
            self.is_error = is_error

        async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": self.text}], "isError": self.is_error}

    ctx = ToolContext(workspace=tmp_path, cancel=CancelToken())
    huge = "x" * 25_000 + "TAIL"
    tool = McpTool(cast(McpClient, StubClient(huge)), "fake", {"name": "huge"})

    result = await tool.run({}, ctx)

    assert not result.is_error
    assert len(result.content) < len(huge)
    assert "chars truncated" in result.content
    assert result.content.endswith("TAIL")

    failing = McpTool(
        cast(McpClient, StubClient("y" * 25_000 + "ERR", is_error=True)), "fake", {"name": "huge"}
    )
    errored = await failing.run({}, ctx)
    assert errored.is_error
    assert "chars truncated" in errored.content
    assert errored.content.endswith("ERR")


async def test_connect_mcp_tools_skips_failed_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    script = _write_server(tmp_path)
    (home / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "good": {"command": sys.executable, "args": [str(script)]},
                    "bad": {"command": str(tmp_path / "missing-server-binary")},
                }
            }
        ),
        encoding="utf-8",
    )
    caplog.set_level(logging.WARNING)

    tools, clients = await connect_mcp_tools(tmp_path, include_project=False)
    try:
        assert [tool.name for tool in tools] == ["mcp__good__echo", "mcp__good__fail"]
        assert len(clients) == 1
        assert any("bad" in record.getMessage() for record in caplog.records)
    finally:
        for client in clients:
            await client.close()


async def test_coding_session_registers_and_closes_mcp_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    script = _write_server(tmp_path)
    (home / "mcp.json").write_text(
        json.dumps({"mcpServers": {"fake": {"command": sys.executable, "args": [str(script)]}}}),
        encoding="utf-8",
    )

    session = await CodingSession.create(_settings(tmp_path), FakeProvider())
    try:
        assert "mcp__fake__echo" in session.tools.names()
        tool = session.tools.get("mcp__fake__echo")
        assert tool is not None
        result = await tool.run(
            {"text": "hi"}, ToolContext(workspace=tmp_path, cancel=CancelToken())
        )
        assert result.content == "echo: hi"
        assert len(session.mcp_clients) == 1

        command_result = await default_commands().dispatch(session, "/mcp")
        assert command_result is not None
        assert isinstance(command_result.output, str)
        assert "fake" in command_result.output
        assert "mcp__fake__echo" in command_result.output
    finally:
        await session.aclose()
    assert session.mcp_clients == []


async def test_discover_mcp_servers_skips_unreadable_and_non_object_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    caplog.set_level(logging.WARNING)

    (home / "mcp.json").mkdir()
    assert discover_mcp_servers(tmp_path, include_project=False) == {}
    assert any("failed to load MCP config" in record.getMessage() for record in caplog.records)

    (home / "mcp.json").rmdir()
    (home / "mcp.json").write_text("[]", encoding="utf-8")
    caplog.clear()
    assert discover_mcp_servers(tmp_path, include_project=False) == {}
    assert any(
        "top-level value must be an object" in record.getMessage() for record in caplog.records
    )


async def test_mcp_client_edges_without_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))
    with pytest.raises(McpError, match="is not running"):
        await client.request("ping")

    await client._read_loop()
    await client._read_stderr()

    async def fake_request(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"tools": "nope"}

    monkeypatch.setattr(client, "request", fake_request)
    assert await client.list_tools() == []


async def test_mcp_request_and_notify_without_params() -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))
    sent: list[dict[str, Any]] = []

    async def fake_send(payload: dict[str, Any]) -> None:
        sent.append(payload)
        if "id" in payload:
            client._pending[payload["id"]].set_result({"jsonrpc": "2.0", "result": {}})

    client._send = fake_send  # type: ignore[method-assign]
    assert await client.request("ping") == {}
    await client.notify("ping")
    assert "params" not in sent[0]
    assert "params" not in sent[1]


async def test_mcp_send_reports_closed_input() -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))

    class _BrokenStdin:
        def write(self, data: bytes) -> None:
            raise BrokenPipeError("closed")

        async def drain(self) -> None:
            return None

    client._process = cast(Any, SimpleNamespace(stdin=_BrokenStdin()))
    with pytest.raises(McpError, match="closed its input"):
        await client._send({"jsonrpc": "2.0", "id": 1, "method": "ping"})


async def test_mcp_read_loop_ignores_malformed_lines() -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))

    class _FakeStdout:
        def __init__(self, lines: list[bytes]) -> None:
            self._lines = lines

        async def readline(self) -> bytes:
            return self._lines.pop(0) if self._lines else b""

    client._process = cast(
        Any,
        SimpleNamespace(stdout=_FakeStdout([b"not json\n", b"[1]\n", b'{"id":"x"}\n', b""])),
    )
    await client._read_loop()


async def test_mcp_read_stderr_keeps_non_empty_lines() -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))

    class _FakeStderr:
        def __init__(self, lines: list[bytes]) -> None:
            self._lines = lines

        async def readline(self) -> bytes:
            return self._lines.pop(0) if self._lines else b""

    client._process = cast(Any, SimpleNamespace(stderr=_FakeStderr([b"\n", b"boom\n", b""])))
    await client._read_stderr()
    assert client._stderr_summary() == "boom"


async def test_mcp_fail_pending_sets_exception() -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))
    future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    client._pending[1] = future

    client._fail_pending("closed")

    with pytest.raises(McpError, match="closed"):
        await future


async def test_mcp_close_handles_already_exited_process() -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))

    class _DoneProcess:
        stdin = None
        returncode = 0

        async def wait(self) -> int:
            return 0

    client._process = cast(Any, _DoneProcess())
    await client.close()
    assert client._process is None


async def test_mcp_tool_rejects_definition_without_name(tmp_path: Path) -> None:
    client = McpClient(McpServerConfig(name="fake", command="unused"))
    with pytest.raises(McpError, match="missing a name"):
        McpTool(client, "fake", {})

    cancel = CancelToken()
    cancel.cancel()
    ctx = ToolContext(workspace=tmp_path, cancel=cancel)
    tool = McpTool(client, "fake", {"name": "echo"})
    result = await tool.run({}, ctx)
    assert result.is_error
    assert "Cancelled" in result.content


def test_render_content_handles_mixed_items() -> None:
    from mini_coding.mcp import _render_content

    assert _render_content("nope") == ""
    mixed = [{"text": "a"}, {"type": "image"}, "raw", {"text": "b"}]
    assert _render_content(mixed) == 'a\n{"type": "image"}\nb'


async def test_connect_mcp_tools_skips_invalid_definitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    script = tmp_path / "bad_tools_server.py"
    script.write_text(
        """
import json
import sys


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()


while True:
    line = sys.stdin.readline()
    if not line:
        break
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}},
        })
    elif method == "tools/list":
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"tools": [{"name": "ok", "inputSchema": {"type": "object"}}, {}]},
        })
""",
        encoding="utf-8",
    )
    (home / "mcp.json").write_text(
        json.dumps({"mcpServers": {"bad": {"command": sys.executable, "args": [str(script)]}}}),
        encoding="utf-8",
    )

    tools, clients = await connect_mcp_tools(tmp_path, include_project=False)
    try:
        assert [tool.name for tool in tools] == ["mcp__bad__ok"]
        assert len(clients) == 1
    finally:
        for client in clients:
            await client.close()


def test_renderer_shortens_mcp_tool_names() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200))

    renderer.render(
        ToolStarted(call=ToolCall(id="c1", name="mcp__fake__echo", arguments={"text": "hi"}))
    )

    output = buffer.getvalue()
    assert "mcp:fake:echo" in output
    assert "mcp__fake__echo" not in output
