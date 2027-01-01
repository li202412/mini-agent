"""Minimal MCP stdio client and AgentTool adapter for remote MCP tools."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import deque
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mini_agent import __version__
from mini_agent.tools import AgentToolResult, ToolContext
from mini_coding import paths
from mini_coding.config_file import load_config_file

MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_REQUEST_TIMEOUT = 30.0
MCP_CONFIG_FILENAME = ".mcp.json"
TOOL_NAME_PREFIX = "mcp__"
MAX_MCP_OUTPUT_CHARS = 20_000

logger = logging.getLogger(__name__)


class McpError(RuntimeError):
    """Raised when an MCP server fails to start, stops, or returns an error."""


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    """Connection settings for one stdio MCP server."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = MCP_REQUEST_TIMEOUT


def discover_mcp_servers(
    workspace: Path,
    *,
    include_project: bool = True,
    config_path: Path | None = None,
) -> dict[str, McpServerConfig]:
    """Merge MCP configs: user mcp.json < config.toml < trusted project .mcp.json."""
    configs: dict[str, McpServerConfig] = {}
    for name, config in _load_config_file(paths.mini_home() / "mcp.json").items():
        configs[name] = config
    file_config = load_config_file(config_path)
    for name, spec in file_config.mcp_servers.items():
        configs[name] = McpServerConfig(
            name=spec.name,
            command=spec.command,
            args=spec.args,
            env=dict(spec.env),
            timeout_seconds=spec.timeout_seconds,
        )
    if include_project:
        project_path = Path(workspace) / MCP_CONFIG_FILENAME
        for name, config in _load_config_file(project_path).items():
            configs[name] = config
    return {name: configs[name] for name in sorted(configs)}


def _load_config_file(path: Path) -> dict[str, McpServerConfig]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("failed to load MCP config %s: %s", path, exc)
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.warning("failed to load MCP config %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("invalid MCP config %s: top-level value must be an object", path)
        return {}
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        logger.warning("invalid MCP config %s: missing 'mcpServers' object", path)
        return {}
    result: dict[str, McpServerConfig] = {}
    for name, raw in servers.items():
        if not isinstance(name, str) or not isinstance(raw, dict):
            continue
        command = raw.get("command")
        if not isinstance(command, str) or not command.strip():
            continue
        raw_args = raw.get("args", [])
        args = tuple(str(arg) for arg in raw_args) if isinstance(raw_args, list) else ()
        raw_env = raw.get("env", {})
        env = (
            {str(key): str(value) for key, value in raw_env.items()}
            if isinstance(raw_env, dict)
            else {}
        )
        raw_timeout = raw.get("timeout_seconds", MCP_REQUEST_TIMEOUT)
        timeout = (
            float(raw_timeout)
            if isinstance(raw_timeout, (int, float))
            and not isinstance(raw_timeout, bool)
            and raw_timeout > 0
            else MCP_REQUEST_TIMEOUT
        )
        result[name] = McpServerConfig(
            name=name,
            command=command,
            args=args,
            env=env,
            timeout_seconds=timeout,
        )
    return result


class McpClient:
    """JSON-RPC 2.0 client speaking the newline-delimited MCP stdio transport."""

    def __init__(self, config: McpServerConfig, *, timeout: float | None = None) -> None:
        self.config = config
        self.timeout = config.timeout_seconds if timeout is None else timeout
        self._process: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._write_lock = asyncio.Lock()

    async def start(self) -> None:
        environment = {**os.environ, **self.config.env}
        try:
            self._process = await asyncio.create_subprocess_exec(
                self.config.command,
                *self.config.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=environment,
            )
        except OSError as exc:
            raise McpError(f"failed to start MCP server {self.config.name!r}: {exc}") from exc
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def initialize(self) -> dict[str, Any]:
        result = await self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "minicoding", "version": __version__},
            },
        )
        await self.notify("notifications/initialized", {})
        return result

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self.request("tools/list", {})
        tools = result.get("tools")
        if not isinstance(tools, list):
            return []
        return [tool for tool in tools if isinstance(tool, dict)]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await self.request("tools/call", {"name": name, "arguments": arguments})

    async def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[request_id] = future
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            await self._send(payload)
            response = await asyncio.wait_for(future, timeout=self.timeout)
        except TimeoutError as exc:
            summary = self._stderr_summary()
            suffix = f" (stderr: {summary})" if summary else ""
            raise McpError(f"MCP request {method} timed out{suffix}") from exc
        finally:
            self._pending.pop(request_id, None)
        error = response.get("error")
        if isinstance(error, dict):
            message = str(error.get("message", "unknown error"))
            raise McpError(f"MCP error from {self.config.name}: {message}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._send(payload)

    async def close(self) -> None:
        process = self._process
        self._process = None
        if self._reader_task is not None:
            self._reader_task.cancel()
            await asyncio.gather(self._reader_task, return_exceptions=True)
            self._reader_task = None
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            await asyncio.gather(self._stderr_task, return_exceptions=True)
            self._stderr_task = None
        self._fail_pending(f"MCP server {self.config.name!r} closed")
        if process is None:
            return
        if process.stdin is not None:
            with suppress(Exception):
                process.stdin.close()
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except TimeoutError:
                process.kill()
                await process.wait()

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._process is None or self._process.stdin is None:
            raise McpError(f"MCP server {self.config.name!r} is not running")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        async with self._write_lock:
            try:
                self._process.stdin.write(line.encode("utf-8"))
                await self._process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError) as exc:
                raise McpError(f"MCP server {self.config.name!r} closed its input") from exc

    async def _read_loop(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                try:
                    message = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                request_id = message.get("id")
                if not isinstance(request_id, int):
                    continue
                future = self._pending.get(request_id)
                if future is not None and not future.done():
                    future.set_result(message)
        finally:
            self._fail_pending(f"MCP server {self.config.name!r} stopped")

    async def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        while True:
            raw = await process.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                self._stderr_tail.append(line)

    def _stderr_summary(self) -> str:
        return " | ".join(list(self._stderr_tail)[-3:])

    def _fail_pending(self, message: str) -> None:
        summary = self._stderr_summary()
        if summary:
            message = f"{message} (stderr: {summary})"
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(McpError(message))


class McpTool:
    """Adapt one remote MCP tool to the kernel's AgentTool protocol."""

    def __init__(self, client: McpClient, server: str, definition: dict[str, Any]) -> None:
        remote_name = definition.get("name")
        if not isinstance(remote_name, str) or not remote_name:
            raise McpError("MCP tool definition is missing a name")
        self.client = client
        self.server = server
        self.remote_name = remote_name
        self.name = f"{TOOL_NAME_PREFIX}{server}__{remote_name}"
        description = definition.get("description")
        self.description = description if isinstance(description, str) else ""
        schema = definition.get("inputSchema")
        self.parameters: dict[str, Any] = (
            schema if isinstance(schema, dict) else {"type": "object", "properties": {}}
        )

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        if ctx.cancel.cancelled:
            return AgentToolResult("Cancelled before execution.", is_error=True)
        try:
            result = await self.client.call_tool(self.remote_name, arguments)
        except McpError as exc:
            return AgentToolResult(str(exc), is_error=True)
        is_error = bool(result.get("isError", False))
        rendered = _render_content(result.get("content")) or "(no output)"
        return AgentToolResult(_truncate_output(rendered), is_error=is_error)


def _truncate_output(text: str) -> str:
    if len(text) <= MAX_MCP_OUTPUT_CHARS:
        return text
    head = MAX_MCP_OUTPUT_CHARS // 2
    tail = MAX_MCP_OUTPUT_CHARS - head
    omitted = len(text) - MAX_MCP_OUTPUT_CHARS
    return f"{text[:head]}\n... [{omitted} chars truncated] ...\n{text[-tail:]}"


def _render_content(raw: object) -> str:
    if not isinstance(raw, list):
        return ""
    parts: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
    return "\n".join(parts)


async def connect_mcp_tools(
    workspace: Path,
    *,
    include_project: bool = True,
) -> tuple[list[McpTool], list[McpClient]]:
    """Start configured MCP servers and wrap their tools; failures are logged."""
    configs = discover_mcp_servers(workspace, include_project=include_project)
    tools: list[McpTool] = []
    clients: list[McpClient] = []
    for config in configs.values():
        client = McpClient(config)
        try:
            await client.start()
            await client.initialize()
            definitions = await client.list_tools()
        except McpError as exc:
            logger.warning("MCP server %s unavailable: %s", config.name, exc)
            await client.close()
            continue
        clients.append(client)
        for definition in definitions:
            try:
                tools.append(McpTool(client, config.name, definition))
            except McpError:
                continue
    return tools, clients


async def close_mcp_clients(clients: Sequence[McpClient]) -> None:
    for client in clients:
        await client.close()
