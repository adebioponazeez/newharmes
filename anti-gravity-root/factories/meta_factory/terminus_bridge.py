"""Terminus Bridge (L7): multi-workspace protocol sync + conflict resolution.

Grounded on source-control semantics applied to agent state (Meta DevMate):
Git-like "push/pull/resolve" for protocol blueprints.  Each workspace publishes
its pinned blueprint; a divergent hash produces an explicit CONFLICT that must
be resolved by a named reviewer before it can be pulled -- no silent last-writer
wins.  State persists to `workspaces/terminus-bridge/sync-state.json`.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from observability.traces import Tracer
from protocols.meta.meta_protocol import MetaProtocol


class BridgeError(ValueError):
    pass


@dataclass
class SyncRecord:
    workspace_id: str
    protocol_hash: str
    blueprint: dict[str, Any]
    version: str
    status: str  # published | synced | conflict
    ts: float
    prev_hash: str | None = None
    resolved_hash: str | None = None
    resolved_by: str = ""
    # hash -> blueprint history so a resolved conflict can pull the OLD version
    blueprints: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "protocol_hash": self.protocol_hash,
            "blueprint": self.blueprint,
            "version": self.version,
            "status": self.status,
            "ts": self.ts,
            "prev_hash": self.prev_hash,
            "resolved_hash": self.resolved_hash,
            "resolved_by": self.resolved_by,
            "blueprints": self.blueprints,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SyncRecord":
        return cls(
            workspace_id=data["workspace_id"],
            protocol_hash=data["protocol_hash"],
            blueprint=data.get("blueprint", {}),
            version=data.get("version", ""),
            status=data.get("status", "published"),
            ts=data.get("ts", 0.0),
            prev_hash=data.get("prev_hash"),
            resolved_hash=data.get("resolved_hash"),
            resolved_by=data.get("resolved_by", ""),
            blueprints=data.get("blueprints", {}),
        )


class TerminusBridge:
    def __init__(self, root: Path | str, tracer: Tracer | None = None) -> None:
        self.root = Path(root).resolve()
        self.tracer = tracer or Tracer()
        self.state_path = self.root / "sync-state.json"
        self.ledger: dict[str, SyncRecord] = {}
        self._load()

    # -- publish ------------------------------------------------------------
    def publish(self, workspace_id: str, meta: MetaProtocol) -> SyncRecord:
        blueprint = meta.export_blueprint()
        prev = self.ledger.get(workspace_id)
        history: dict[str, dict[str, Any]] = dict(prev.blueprints) if prev else {}
        history[blueprint["hash"]] = blueprint
        # Bounded history: keep the newest 8 versions (memory/disk bound).
        if len(history) > 8:
            for key in sorted(history)[: len(history) - 8]:
                history.pop(key, None)
        if prev is None:
            status = "published"
        elif prev.protocol_hash == blueprint["hash"]:
            status = prev.status
        else:
            status = "conflict"
        record = SyncRecord(
            workspace_id=workspace_id,
            protocol_hash=blueprint["hash"],
            blueprint=blueprint,
            version=blueprint.get("version", ""),
            status=status,
            ts=time.time(),
            prev_hash=prev.protocol_hash if prev is not None else None,
            blueprints=history,
        )
        self.ledger[workspace_id] = record
        self._save()
        self.tracer.emit("terminus.publish", workspace_id=workspace_id,
                         hash=record.protocol_hash, status=record.status,
                         prev_hash=record.prev_hash)
        return record

    # -- pull ---------------------------------------------------------------
    def pull(self, workspace_id: str, target: MetaProtocol) -> bool:
        """Import the resolved (or latest) blueprint; raises on unknown/unresolved.

        Returns True only when the imported protocol re-derives the exact
        pinned hash (integrity verified).
        """
        record = self.ledger.get(workspace_id)
        if record is None:
            raise BridgeError(f"unknown workspace: {workspace_id}")
        if record.status == "conflict" and record.resolved_hash is None:
            self.tracer.emit("terminus.pull.blocked", workspace_id=workspace_id,
                             reason="unresolved conflict", hash=record.protocol_hash)
            raise BridgeError(f"workspace '{workspace_id}' has an unresolved conflict")
        chosen = record.resolved_hash or record.protocol_hash
        blueprint = record.blueprints.get(chosen, record.blueprint)
        target.import_blueprint(blueprint)
        rebuilt = target.distill().hash
        ok = rebuilt == chosen
        self.tracer.emit("terminus.pull", workspace_id=workspace_id,
                         hash=chosen, verified=ok)
        return ok

    # -- conflict resolution ------------------------------------------------
    def resolve(self, workspace_id: str, chosen_hash: str,
                reviewer: str = "terminus-architect") -> SyncRecord:
        record = self.ledger.get(workspace_id)
        if record is None:
            raise BridgeError(f"unknown workspace: {workspace_id}")
        if record.status != "conflict":
            raise BridgeError(f"workspace '{workspace_id}' is not in conflict")
        if chosen_hash not in {record.protocol_hash, record.prev_hash}:
            raise BridgeError("chosen hash must be one of the conflicting hashes")
        record.status = "synced"
        record.resolved_hash = chosen_hash
        record.resolved_by = reviewer
        self.ledger[workspace_id] = record
        self._save()
        self.tracer.emit("terminus.resolve", workspace_id=workspace_id,
                         hash=chosen_hash, reviewer=reviewer)
        return record

    # -- queries ------------------------------------------------------------
    def conflicts(self) -> list[SyncRecord]:
        return [r for r in self.ledger.values() if r.status == "conflict"]

    def records(self) -> list[SyncRecord]:
        return list(self.ledger.values())

    def ledger_state(self) -> dict[str, Any]:
        return {
            "workspaces": len(self.ledger),
            "conflicts": len(self.conflicts()),
            "records": [r.to_dict() for r in self.ledger.values()],
        }

    # -- persistence --------------------------------------------------------
    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps({"records": [r.to_dict() for r in self.ledger.values()]},
                       indent=2) + "\n", encoding="utf-8")

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return
        for rec in data.get("records", []):
            r = SyncRecord.from_dict(rec)
            self.ledger[r.workspace_id] = r
