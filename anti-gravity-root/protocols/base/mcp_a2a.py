"""Agentic protocol buffers (L3): MCP-shaped JSON-RPC + A2A-shaped task/agent-card.

Grounded on:
  * MCP spec (JSON-RPC 2.0 envelope, message types initialize/tools/call,
    content blocks) -- donated to Linux Foundation Agentic AI Foundation 2025-12-09.
  * A2A protocol v0.3 (AgentCard, Task, Artifact, Message) -- a2aproject/A2A.

These are *shaped* message models, not full spec implementations: they satisfy
the interoperability contract (envelope + content + task/artifact model) with
zero dependencies, and can be exchanged for official SDKs via the backend
plugin seam without changing orchestration code.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

MCP_SPEC_VERSION = "2025-11-25"
A2A_SPEC_VERSION = "0.3.0"
JSONRPC = "2.0"


class ProtocolError(ValueError):
    pass


# -- MCP-shaped --------------------------------------------------------------
def mcp_request(method: str, params: dict[str, Any] | None = None,
                request_id: str | None = None) -> dict[str, Any]:
    return {
        "jsonrpc": JSONRPC,
        "id": request_id or uuid.uuid4().hex[:16],
        "method": method,
        "params": params or {},
    }


def mcp_response(request_id: str, result: Any = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    msg = {"jsonrpc": JSONRPC, "id": request_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    return msg


def content_block(text: str, block_type: str = "text") -> dict[str, Any]:
    if block_type != "text":
        raise ProtocolError("only text content blocks are modeled here")
    return {"type": block_type, "text": text}


def validate_envelope(message: dict[str, Any]) -> dict[str, Any]:
    """Reject anything that is not a well-formed JSON-RPC 2.0 request/response."""
    if not isinstance(message, dict):
        raise ProtocolError("message must be an object")
    if message.get("jsonrpc") != JSONRPC:
        raise ProtocolError("jsonrpc must be 2.0")
    if "id" not in message:
        raise ProtocolError("missing id")
    has_method = "method" in message
    has_result_or_error = "result" in message or "error" in message
    if has_method == has_result_or_error:
        raise ProtocolError("message is neither a request nor a response")
    return message


# -- A2A-shaped --------------------------------------------------------------
@dataclass(frozen=True)
class AgentCard:
    name: str
    description: str
    version: str
    url: str
    skills: tuple[dict[str, Any], ...] = ()
    capabilities: tuple[str, ...] = ("streaming",)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "url": self.url,
            "skills": list(self.skills),
            "capabilities": list(self.capabilities),
            "protocolVersion": A2A_SPEC_VERSION,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentCard":
        required = ("name", "description", "version", "url")
        missing = [k for k in required if not data.get(k)]
        if missing:
            raise ProtocolError(f"agent card missing fields: {missing}")
        return cls(
            name=data["name"],
            description=data["description"],
            version=data["version"],
            url=data["url"],
            skills=tuple(data.get("skills", ())),
            capabilities=tuple(data.get("capabilities", ("streaming",))),
        )


@dataclass(frozen=True)
class Task:
    task_id: str
    session_id: str
    status: str
    artifacts: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    @classmethod
    def new(cls, task_id: str | None = None, session_id: str | None = None,
            status: str = "submitted") -> "Task":
        return cls(
            task_id=task_id or uuid.uuid4().hex[:16],
            session_id=session_id or uuid.uuid4().hex[:16],
            status=status,
        )

    def add_artifact(self, name: str, mime_type: str, data: Any,
                     artifact_type: str = "artifact") -> "Task":
        if mime_type.startswith("text/"):
            part: dict[str, Any] = {"type": "text", "text": data}
        else:
            part = {"type": "file", "file": {"name": name, "bytes": data}}
        artifact = {
            "artifactType": artifact_type,
            "name": name,
            "mimeType": mime_type,
            "parts": [part],
        }
        return Task(self.task_id, self.session_id, self.status,
                    self.artifacts + (artifact,), self.metadata, self.created_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.task_id,
            "sessionId": self.session_id,
            "status": self.status,
            "artifacts": list(self.artifacts),
            "metadata": self.metadata,
            "createdAt": self.created_at,
            "protocolVersion": A2A_SPEC_VERSION,
        }


def serialize(task: Task) -> str:
    return json.dumps(task.to_dict(), sort_keys=True)


def parse_task(raw: str) -> Task:
    data = json.loads(raw)
    if not isinstance(data, dict) or not {"id", "sessionId", "status"} <= set(data):
        raise ProtocolError("invalid task envelope")
    return Task(
        task_id=data["id"],
        session_id=data["sessionId"],
        status=data["status"],
        artifacts=tuple(data.get("artifacts", ())),
        metadata=data.get("metadata", {}),
        created_at=data.get("createdAt", time.time()),
    )
