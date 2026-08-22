"""L3 validation: MCP-shaped envelopes and A2A-shaped agent cards/tasks."""
from __future__ import annotations

from _util import raises

from protocols.base.mcp_a2a import (
    A2A_SPEC_VERSION,
    MCP_SPEC_VERSION,
    AgentCard,
    ProtocolError,
    Task,
    content_block,
    mcp_request,
    mcp_response,
    parse_task,
    serialize,
    validate_envelope,
)


def test_mcp_request_shape():
    msg = mcp_request("tools/call", {"name": "git"})
    assert msg["jsonrpc"] == "2.0"
    assert msg["method"] == "tools/call"
    validate_envelope(msg)  # no raise


def test_mcp_response_shape():
    msg = mcp_response("id-1", result={"content": [content_block("hi")]})
    assert msg["id"] == "id-1"
    validate_envelope(msg)
    assert msg["result"]["content"][0]["text"] == "hi"


def test_malformed_envelope_rejected():
    with raises(ProtocolError):
        validate_envelope({"method": "x"})  # no jsonrpc
    with raises(ProtocolError):
        validate_envelope({"jsonrpc": "2.0", "id": "1", "method": "a", "result": "b"})


def test_agent_card_roundtrip():
    card = AgentCard(
        name="coder-1",
        description="writes code in workspace",
        version="1.0",
        url="https://example.local/agents/coder",
        skills=({"id": "write", "name": "write scoped files"},),
    )
    assert card.to_dict()["protocolVersion"] == A2A_SPEC_VERSION
    assert AgentCard.from_dict(card.to_dict()) == card


def test_agent_card_requires_fields():
    with raises(ProtocolError):
        AgentCard.from_dict({"name": "x"})


def test_task_artifact_roundtrip():
    task = Task.new().add_artifact("summary.md", "text/markdown", "# done")
    assert task.artifacts[0]["parts"][0]["text"] == "# done"
    restored = parse_task(serialize(task))
    assert restored.task_id == task.task_id
    assert restored.status == task.status
    assert restored.artifacts == task.artifacts


def test_task_parse_rejects_garbage():
    with raises(ProtocolError):
        parse_task('{"nope": 1}')


def test_spec_constants_pinned():
    assert MCP_SPEC_VERSION == "2025-11-25"
    assert A2A_SPEC_VERSION == "0.3.0"
