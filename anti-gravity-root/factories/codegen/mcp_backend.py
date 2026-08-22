"""MCP/A2A FactoryBackend (production hook).

McpFactoryBackend adapts ANY conformance MCP server to the SoftwareFactory
backend seam: plan/execute/verify become `tools/call` over the real MCP stdio
transport (protocols/base/mcp_stdio.py).  The reference endpoint is
scripts/demo_mcp_server.py; swap `client` for Claude Desktop-style MCP servers
or an in-repo agent server without touching orchestration.

AgentCardDirectory publishes A2A-style agent cards (the L3 discovery object:
/.well-known/agent-card) for every role in the factory, so cross-protocol
discovery works alongside MCP tool calling.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factories.codegen.software_factory import (
    FactoryBackend,
    FactoryError,
    TransientError,
)
from protocols.base.mcp_a2a import AgentCard
from protocols.base.mcp_stdio import McpError, McpStdioClient

ROLE_CARDS: dict[str, dict[str, str]] = {
    "manager": ("ManagerAgent", "Plans jobs, dispatches specialists, owns verify"),
    "architect": ("Architect", "Designs before code; writes design artifacts"),
    "coder": ("Coder", "Implements in the scoped workspace; runs its tests"),
    "tester": ("Tester", "Runs the test suite independently"),
    "security": ("Security", "Audits artifact credentials, paths and policies"),
    "verifier": ("Verifier", "Independent reviewer; only its verdict can merge"),
}


class McpFactoryBackend(FactoryBackend):
    """FactoryBackend that drives an MCP server over stdio (tools/call)."""

    def __init__(self, client: McpStdioClient) -> None:
        self.client = client

    async def plan(self, issue: dict[str, Any]) -> dict[str, Any]:
        return await self._payload("factory_plan", {"issue": issue})

    async def execute(self, role: str, plan: dict[str, Any],
                      workspace: Path) -> dict[str, Any]:
        args = {"role": role, "plan": plan, "workspace": str(workspace)}
        return await self._payload("factory_execute", args, transient=True)

    async def verify(self, plan: dict[str, Any],
                     results: dict[str, dict[str, Any]],
                     workspace: Path) -> dict[str, Any]:
        return await self._payload("factory_verify", {
            "plan": plan, "results": results, "workspace": str(workspace)})

    async def _payload(self, tool: str, arguments: dict[str, Any],
                       transient: bool = False) -> dict[str, Any]:
        try:
            text = await self.client.tool_text(tool, arguments)
        except McpError as exc:
            # Server tool-level errors on execute are recoverable (transient)
            # so the factory retries with backoff; everything else is fatal.
            if transient:
                raise TransientError(f"MCP execute error: {exc.message}") from exc
            raise FactoryError(f"MCP {tool} failed: {exc.message}") from exc
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise FactoryError(f"MCP {tool} returned non-JSON payload") from exc


class AgentCardDirectory:
    """Publish/discover A2A AgentCards for factory roles (L3 discovery)."""

    def __init__(self, base_url: str = "http://localhost:8000") -> None:
        self.base_url = base_url.rstrip("/")
        self._cards: dict[str, AgentCard] = {}

    def build(self, roles: list[str] | None = None) -> dict[str, AgentCard]:
        roles = roles or list(ROLE_CARDS)
        for role in roles:
            name, description = ROLE_CARDS[role]
            self._cards[role] = AgentCard(
                name=name, description=description, version="0.3.0",
                url=f"{self.base_url}/agents/{role}",
                skills=({"id": role, "name": f"execute as {role}"},),
                capabilities=("streaming",),
            )
        return dict(self._cards)

    def write(self, directory: Path) -> list[Path]:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for role, card in self._cards.items():
            target = directory / f"{role}.json"
            target.write_text(json.dumps(card.to_dict(), indent=2) + "\n", encoding="utf-8")
            written.append(target)
        # A2A convention: aggregate discovery file.
        index = directory / "agent-card.json"
        index.write_text(json.dumps({
            "protocolVersion": "0.3.0",
            "agents": [self._cards[r].to_dict() for r in sorted(self._cards)],
        }, indent=2) + "\n", encoding="utf-8")
        written.append(index)
        return written

    @classmethod
    def load(cls, directory: Path) -> dict[str, AgentCard]:
        cards: dict[str, AgentCard] = {}
        for path in sorted(Path(directory).glob("*.json")):
            if path.name == "agent-card.json":
                continue
            cards[path.stem] = AgentCard.from_dict(json.loads(path.read_text()))
        return cards

    def get(self, role: str) -> AgentCard:
        if role not in self._cards:
            raise KeyError(f"no agent card for role: {role}")
        return self._cards[role]
