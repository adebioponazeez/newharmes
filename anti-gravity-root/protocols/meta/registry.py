"""Persistent evolution registry (L4): candidates survive restarts.

Same gate semantics as ProtocolEvolutionGate (propose -> pending -> explicit
review -> approved/rejected; no silent activation), but each candidate carries
its full blueprint payload and the ledger is persisted to JSON so a human can
review decisions later -- the chair of the human-review UI.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from protocols.meta.meta_protocol import MetaProtocol


class RegistryError(ValueError):
    pass


@dataclass
class RegistryCandidate:
    candidate_id: str
    label: str
    source: str
    blueprint: dict[str, Any]
    blueprint_hash: str
    blueprint_version: str
    status: str  # pending | approved | rejected
    reviewer: str = ""
    notes: str = ""
    proposed_at: float = 0.0
    decided_at: float = 0.0
    decided: bool = field(default=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "label": self.label,
            "source": self.source,
            "blueprint": self.blueprint,
            "blueprint_hash": self.blueprint_hash,
            "blueprint_version": self.blueprint_version,
            "status": self.status,
            "reviewer": self.reviewer,
            "notes": self.notes,
            "proposed_at": self.proposed_at,
            "decided_at": self.decided_at,
            "decided": self.decided,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RegistryCandidate":
        return cls(**data)


class EvolutionRegistry:
    """Persistent, blueprint-carrying, reviewable evolution ledger."""

    def __init__(self, path: Path | str | None = None,
                 now_fn: Callable[[], float] = time.time) -> None:
        self.path = Path(path) if path else None
        self.now_fn = now_fn
        self._candidates: dict[str, RegistryCandidate] = {}
        if self.path and self.path.exists():
            self.load(self.path)

    # -- lifecycle ----------------------------------------------------------
    def propose(self, meta: MetaProtocol, label: str = "",
                source: str = "terminus") -> RegistryCandidate:
        blueprint = meta.export_blueprint()
        candidate = RegistryCandidate(
            candidate_id=f"ev-{blueprint['hash']}-{uuid.uuid4().hex[:6]}",
            label=label or f"protocol-v{blueprint['version']}",
            source=source,
            blueprint=blueprint,
            blueprint_hash=blueprint["hash"],
            blueprint_version=blueprint["version"],
            status="pending",
            proposed_at=self.now_fn(),
        )
        self._candidates[candidate.candidate_id] = candidate
        self.save()
        return candidate

    def review(self, candidate_id: str, approve: bool,
               reviewer: str = "human", notes: str = "") -> RegistryCandidate:
        candidate = self.get(candidate_id)
        if candidate.status != "pending":
            raise RegistryError(f"candidate already decided: {candidate.status}")
        candidate.status = "approved" if approve else "rejected"
        candidate.reviewer = reviewer
        candidate.notes = notes
        candidate.decided = True
        candidate.decided_at = self.now_fn()
        self.save()
        return candidate

    def auto_review(self, decide: Callable[[RegistryCandidate], bool],
                    reviewer: str = "policy", notes: str = "") -> list[RegistryCandidate]:
        return [self.review(c.candidate_id, bool(decide(c)),
                            reviewer=reviewer, notes=notes)
                for c in self.pending()]

    def apply(self, candidate_id: str, meta: MetaProtocol) -> str:
        """Import an APPROVED blueprint into a protocol and verify the hash.

        Only approved candidates can be applied (no path from rejected/pending).
        """
        candidate = self.get(candidate_id)
        if candidate.status != "approved":
            raise RegistryError(
                f"only approved candidates can be applied (state={candidate.status})")
        meta.import_blueprint(candidate.blueprint)
        restored = meta.distill().hash
        if restored != candidate.blueprint_hash:
            raise RegistryError(
                f"blueprint integrity check failed: {restored} != {candidate.blueprint_hash}")
        return restored

    # -- queries ------------------------------------------------------------
    def get(self, candidate_id: str) -> RegistryCandidate:
        candidate = self._candidates.get(candidate_id)
        if candidate is None:
            raise RegistryError(f"unknown candidate: {candidate_id}")
        return candidate

    def pending(self) -> list[RegistryCandidate]:
        return [c for c in self._candidates.values() if c.status == "pending"]

    def by_status(self, status: str) -> list[RegistryCandidate]:
        return [c for c in self._candidates.values() if c.status == status]

    def all(self) -> list[RegistryCandidate]:
        return sorted(self._candidates.values(), key=lambda c: c.proposed_at)

    def stats(self) -> dict[str, Any]:
        return {
            "total": len(self._candidates),
            "pending": len(self.pending()),
            "approved": len(self.by_status("approved")),
            "rejected": len(self.by_status("rejected")),
        }

    # -- persistence --------------------------------------------------------
    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"candidates": [c.to_dict() for c in self.all()]}, indent=2) + "\n",
            encoding="utf-8")

    def load(self, path: Path | str) -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for item in data.get("candidates", []):
            candidate = RegistryCandidate.from_dict(item)
            self._candidates[candidate.candidate_id] = candidate
