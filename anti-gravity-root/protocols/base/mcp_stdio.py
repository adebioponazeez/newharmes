"""Minimal MCP stdio transport (JSON-RPC 2.0 over stdin/stdout, stdlib only).

This is the real Model Context Protocol wire format -- the same transport the
official SDKs use -- implemented with asyncio subprocesses so the ecosystem
stays zero-dependency and plug-and-play.  It speaks:
  * MCP `initialize` handshake (2025-11-25 spec revision),
  * `notifications/initialized`,
  * `ping`,
  * `tools/list`, `tools/call`.

The demo server (scripts/demo_mcp_server.py) is the reference endpoint used by
the test suite; any conformance MCP server (Claude Desktop, mcp servers in any
language) can be pointed at via the same client -- that is the production hook.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any, Awaitable, Callable

from protocols.base.mcp_a2a import MCP_SPEC_VERSION

JSONRPC = "2.0"


class McpError(RuntimeError):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.message = message
        self.data = data
        super().__init__(f"MCP error {code}: {message}")


class McpStdioClient:
    """Async client for an MCP server speaking newline-delimited JSON-RPC.

    Usage:
        async with McpStdioClient(["python3", "server.py"]) as client:
            tools = await client.tools_list()
            result = await client.tools_call("factory_plan", {"issue": issue})
    """

    def __init__(self, command: list[str], *, cwd: str | os.PathLike | None = None,
                 env: dict[str, str] | None = None,
                 protocol_version: str = MCP_SPEC_VERSION,
                 request_timeout: float = 15.0) -> None:
        if not command:
            raise ValueError("command required")
        self.command = list(command)
        self.cwd = cwd
        self.env = dict(os.environ)
        if env:
            self.env.update(env)
        self.protocol_version = protocol_version
        self.request_timeout = request_timeout
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self.initialized = False
        self.server_info: dict[str, Any] = {}
        self.server_capabilities: dict[str, Any] = {}

    # -- lifecycle ----------------------------------------------------------
    async def __aenter__(self) -> "McpStdioClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def connect(self) -> None:
        if self.initialized:
            return
        self._proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env=self.env,
        )
        result = await self.request(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "anti-gravity-terminus", "version": "0.3.0"},
            },
        )
        self.server_info = result.get("serverInfo", {})
        self.server_capabilities = result.get("capabilities", {})
        await self.notify("notifications/initialized", {})
        self.initialized = True

    async def close(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    self._proc.kill()
                except ProcessLookupError:
                    pass
        self._proc = None
        self.initialized = False

    # -- wire protocol ------------------------------------------------------
    async def request(self, method: str, params: dict[str, Any] | None = None,
                      request_id: str | None = None,
                      timeout: float | None = None) -> dict[str, Any]:
        if self._proc is None or self._proc.returncode is not None:
            raise McpError(-32000, "transport not connected")
        request_id = request_id or uuid.uuid4().hex[:16]
        message = {"jsonrpc": JSONRPC, "id": request_id, "method": method,
                   "params": params or {}}
        async with self._lock:
            await self._send(message)
            response = await self._recv(request_id, timeout or self.request_timeout)
        if "error" in response:
            err = response["error"]
            raise McpError(err.get("code", -1), err.get("message", "unknown error"),
                           err.get("data"))
        return response.get("result", {})

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        message = {"jsonrpc": JSONRPC, "method": method, "params": params or {}}
        async with self._lock:
            await self._send(message)

    async def _send(self, message: dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        line = json.dumps(message, separators=(",", ":")) + "\n"
        self._proc.stdin.write(line.encode("utf-8"))
        await self._proc.stdin.drain()

    async def _recv(self, request_id: str, timeout: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=timeout)
            if not raw:
                stderr = b""
                if self._proc.stderr is not None:
                    try:
                        stderr = await asyncio.wait_for(self._proc.stderr.read(), timeout=0.2)
                    except asyncio.TimeoutError:
                        pass
                raise McpError(-32000, "server closed the stream",
                               stderr.decode(errors="replace")[:400])
            try:
                message = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise McpError(-32700, f"invalid JSON from server: {exc}") from exc
            if message.get("id") == request_id:
                return message
            # Ignore unrelated notifications / responses.

    # -- MCP tools ----------------------------------------------------------
    async def ping(self) -> bool:
        await self.request("ping", {}, timeout=5.0)
        return True

    async def tools_list(self) -> list[dict[str, Any]]:
        result = await self.request("tools/list", {})
        return list(result.get("tools", []))

    async def tools_call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        result = await self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            text = _extract_text(result)
            raise McpError(-32001, text or f"tool {name} reported an error")
        return result

    async def tool_text(self, name: str, arguments: dict[str, Any]) -> str:
        result = await self.tools_call(name, arguments)
        return _extract_text(result)


def _extract_text(result: dict[str, Any]) -> str:
    parts: list[str] = []
    for block in result.get("content", []):
        if block.get("type") == "text":
            parts.append(block.get("text", ""))
        elif block.get("type") == "resource":
            parts.append(block.get("resource", {}).get("text", ""))
    return "\n".join(parts)
