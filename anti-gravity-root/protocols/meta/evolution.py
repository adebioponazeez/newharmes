"""Gated protocol evolution (L4, NFR-GOV-01).

Grounded on bounded recursive self-improvement research (MetaSkill-Evolve,
arXiv:2607.05297 -- recursion is bounded and the improvement operator is a
first-class object) and knowledge-centric self-improvement (arXiv:2607.19592:
distillation produces *proposals* for a shared knowledge base).

Safety contract -- self-modification is NEVER silent:
  * `propose()` snapshots the current protocol as an immutable candidate;
  * the candidate stays `pending` until an explicit reviewer decision;
  * only `review(approve=True)` can promote a blueprint to `active`;
  * a rejected candidate can never become active (no path back);
  * every decision is traced and auditable.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from observability.metrics import Metrics
from observability.traces import Tracer
from protocols.meta.meta_protocol import MetaProtocol


class EvolutionError(ValueError):
    pass


@dataclass(frozen=True)
class EvolutionCandidate:
    candidate_id: str
    label: str
    source: str
    blueprint_hash: str
    blueprint_version: str
    knowledge_count: int
    status: str  # pending | approved | rejected
    reviewer: str = ""
    notes: str = ""
    decided_at: float = 0.0
    proposed_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "label": self.label,
            "source": self.source,
            "blueprint_hash": self.blueprint_hash,
            "blueprint_version": self.blueprint_version,
            "knowledge_count": self.knowledge_count,
            "status": self.status,
            "reviewer": self.reviewer,
            "notes": self.notes,
            "decided_at": self.decided_at,
            "proposed_at": self.proposed_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvolutionCandidate":
        return cls(**data)


class ProtocolEvolutionGate:
    """Turns protocol snapshots into reviewable candidates (no silent mutation).

    `registry` (optional, persistent) mirrors every propose/review decision
    with the full blueprint payload so the human-review dashboard can review
    candidates after the run has ended.  Without a registry the gate remains a
    pure in-process policy gate.
    """

    def __init__(self, meta: MetaProtocol, tracer: Tracer | None = None,
                 metrics: Metrics | None = None, registry: Any = None) -> None:
        self.meta = meta
        self.tracer = tracer or Tracer()
        self.metrics = metrics or Metrics()
        self.registry = registry
        self.candidates: dict[str, EvolutionCandidate] = {}
        self._active_hash: str | None = None
        self._seq = 0
        self._registry_map: dict[str, str] = {}

    # -- lifecycle ----------------------------------------------------------
    def propose(self, label: str = "", source: str = "meta-factory") -> EvolutionCandidate:
        """Snapshot the current protocol as a pending, immutable candidate."""
        self._seq += 1
        blueprint = self.meta.distill()
        candidate = EvolutionCandidate(
            candidate_id=f"ev-{blueprint.hash}-{self._seq}",
            label=label or f"protocol-v{blueprint.version}",
            source=source,
            blueprint_hash=blueprint.hash,
            blueprint_version=blueprint.version,
            knowledge_count=blueprint.knowledge_count,
            status="pending",
            proposed_at=time.time(),
        )
        self.candidates[candidate.candidate_id] = candidate
        if self.registry is not None:
            registry_candidate = self.registry.propose(self.meta, label=label, source=source)
            self._registry_map[candidate.candidate_id] = registry_candidate.candidate_id
        self.metrics.inc("protocol.evolution.proposals")
        self.tracer.emit("protocol.evolution.propose",
                         candidate_id=candidate.candidate_id,
                         hash=candidate.blueprint_hash,
                         action=f"{label or blueprint.version} (pending review)")
        return candidate

    def review(self, candidate_id: str, approve: bool, reviewer: str = "human",
               notes: str = "") -> EvolutionCandidate:
        candidate = self.candidates.get(candidate_id)
        if candidate is None:
            raise EvolutionError(f"unknown candidate: {candidate_id}")
        if candidate.status != "pending":
            raise EvolutionError(f"candidate already decided: {candidate.status}")
        status = "approved" if approve else "rejected"
        decided = EvolutionCandidate(
            candidate_id=candidate.candidate_id,
            label=candidate.label,
            source=candidate.source,
            blueprint_hash=candidate.blueprint_hash,
            blueprint_version=candidate.blueprint_version,
            knowledge_count=candidate.knowledge_count,
            status=status,
            reviewer=reviewer,
            notes=notes,
            decided_at=time.time(),
            proposed_at=candidate.proposed_at,
        )
        self.candidates[candidate_id] = decided
        if approve:
            self._active_hash = candidate.blueprint_hash
            self.metrics.inc("protocol.evolution.approved")
        else:
            self.metrics.inc("protocol.evolution.rejected")
        if self.registry is not None and candidate_id in self._registry_map:
            self.registry.review(self._registry_map[candidate_id], approve,
                                 reviewer=reviewer, notes=notes)
        self.tracer.emit("protocol.evolution.review",
                         candidate_id=candidate_id, approve=approve,
                         reviewer=reviewer, notes=notes,
                         action="ACTIVATED" if approve else "REJECTED")
        return decided

    def auto_review(self, decide: Callable[[EvolutionCandidate], bool],
                    reviewer: str = "policy", notes: str = "") -> list[EvolutionCandidate]:
        """Review all pending candidates with an external policy function."""
        decided = []
        for candidate in list(self.pending()):
            approved = bool(decide(candidate))
            decided.append(self.review(candidate.candidate_id, approved,
                                       reviewer=reviewer, notes=notes))
        return decided

    # -- queries ------------------------------------------------------------
    def pending(self) -> list[EvolutionCandidate]:
        return [c for c in self.candidates.values() if c.status == "pending"]

    @property
    def active_hash(self) -> str | None:
        return self._active_hash

    def decisions(self) -> list[EvolutionCandidate]:
        return [c for c in self.candidates.values() if c.status != "pending"]

    def history(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in sorted(self.candidates.values(),
                                            key=lambda c: c.proposed_at)]

    def export_ledger(self) -> dict[str, Any]:
        return {"active_hash": self._active_hash,
                "candidates": [c.to_dict() for c in self.candidates.values()]}
