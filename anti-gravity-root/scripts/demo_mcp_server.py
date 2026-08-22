#!/usr/bin/env python3
"""Reference MCP server over stdio (newline-delimited JSON-RPC, stdlib only).

Implements the same role contract as DryRunBackend but as a REAL MCP server:
clients speak initialize -> tools/list -> tools/call over stdin/stdout.
Used by tests and as the production reference endpoint; point
McpFactoryBackend at any conformance MCP server instead.

Failure injection via environment (deterministic, for tests):
  AG_DEMO_FAIL_CODER=1         coder returns ok=True, tests_passed=False
  AG_DEMO_TRANSIENT_UNTIL=N    first N coder calls return isError (transient)
  AG_DEMO_SLEEP=SECONDS        simulated latency per tool call (default 0)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factories.codegen.software_factory import DryRunBackend, TransientError  # noqa: E402

SERVER_INFO = {"name": "anti-gravity-demo", "version": "0.3.0"}
PROTOCOL_VERSION = "2025-11-25"
JSONRPC = "2.0"

# The demo has no AI: it delegates the SAME deterministic role logic used by
# DryRunBackend, so the transport is what is under test, not the model.
_dry = DryRunBackend(
    coder_tests_passed=not bool(os.environ.get("AG_DEMO_FAIL_CODER")),
)
_transient_until = int(os.environ.get("AG_DEMO_TRANSIENT_UNTIL", "0"))
_sleep = float(os.environ.get("AG_DEMO_SLEEP", "0"))
_coder_calls = 0


def _respond(request: dict, result: dict | None = None, error: dict | None = None) -> None:
    message = {"jsonrpc": JSONRPC, "id": request.get("id")}
    if error is not None:
        message["error"] = error
    else:
        message["result"] = result or {}
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _text_result(data: dict) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(data, separators=(",", ":"))}],
            "isError": False}


def _error_result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _run(fn, *args):
    return asyncio.run(fn(*args))


def dispatch(internal_method: str, arguments: dict) -> dict:
    global _coder_calls
    if _sleep:
        time.sleep(_sleep)
    if internal_method == "factory_plan":
        return _text_result(_run(_dry.plan, arguments.get("issue", {})))
    if internal_method == "factory_execute":
        role = arguments.get("role", "")
        plan = arguments.get("plan", {})
        workspace = Path(arguments.get("workspace", "."))
        if role == "coder" and _transient_until > 0:
            _coder_calls += 1
            if _coder_calls <= _transient_until:
                return _error_result("injected transient backend failure")
        try:
            return _text_result(_run(_dry.execute, role, plan, workspace))
        except TransientError as exc:
            return _error_result(str(exc))
        except Exception as exc:  # noqa: BLE001 - tool-level error
            return _error_result(f"{type(exc).__name__}: {exc}")
    if internal_method == "factory_verify":
        return _text_result(_run(_dry.verify,
                                 arguments.get("plan", {}),
                                 arguments.get("results", {}),
                                 Path(arguments.get("workspace", "."))))
    return _error_result(f"unknown tool: {internal_method}")


TOOLS = [
    {"name": "factory_plan",
     "description": "Plan an issue into a bounded step list",
     "inputSchema": {"type": "object",
                     "properties": {"issue": {"type": "object"}},
                     "required": ["issue"]}},
    {"name": "factory_execute",
     "description": "Execute a specialist role (architect|coder|tester|security)",
     "inputSchema": {"type": "object",
                     "properties": {"role": {"type": "string"},
                                    "plan": {"type": "object"},
                                    "workspace": {"type": "string"}},
                     "required": ["role", "plan", "workspace"]}},
    {"name": "factory_verify",
     "description": "Independently verify a job",
     "inputSchema": {"type": "object",
                     "properties": {"plan": {"type": "object"},
                                    "results": {"type": "object"},
                                    "workspace": {"type": "string"}},
                     "required": ["plan", "results", "workspace"]}},
]


def handle(message: dict) -> None:
    method = message.get("method")
    request_id = message.get("id")

    if method == "initialize":
        _respond(message, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
        return
    if method in ("notifications/initialized",) or request_id is None:
        return
    if method == "ping":
        _respond(message, {})
        return
    if method == "tools/list":
        _respond(message, {"tools": TOOLS})
        return
    if method == "tools/call":
        params = message.get("params", {})
        name = params.get("name", "")
        if name not in {t["name"] for t in TOOLS}:
            _respond(message, error={"code": -32601, "message": f"unknown tool: {name}"})
            return
        result = dispatch(name, params.get("arguments", {}))
        _respond(message, result)
        return
    _respond(message, error={"code": -32601, "message": f"unknown method: {method}"})


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            handle(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
