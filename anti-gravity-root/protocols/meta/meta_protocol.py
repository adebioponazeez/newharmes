"""Meta-protocol layer (L4): contract registry, knowledge-centric evolution, versioning.

Grounded on: SEMAP's protocol-driven methodology and Qualixar OS's behavioral
contracts + consensus judges -- but implemented honestly: "evolution" here is a
deterministic, auditable accumulate-and-distill pipeline.  Candidate upgrades
are emitted as blueprints; a human/model review gate is REQUIRED before a
blueprint can become the active protocol.  Self-modification without a gate is
an NFR violation (governance & safety), not a feature.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

from protocols.verification.contracts import BehavioralContract


@dataclass(frozen=True)
class EvolutionInsight:
    success: bool
    source: str
    observation: str
    contract_role: str | None
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "source": self.source,
            "observation": self.observation,
            "contract_role": self.contract_role,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ProtocolBlueprint:
    version: str
    hash: str
    contracts: dict[str, dict[str, Any]]
    knowledge_count: int
    proposed_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "hash": self.hash,
            "contracts": self.contracts,
            "knowledge_count": self.knowledge_count,
            "proposed_at": self.proposed_at,
        }


class MetaProtocol:
    """Registers behavioral contracts, accumulates evidence, distills blueprints.

    Every mutation bumps a monotonic version so orchestration can pin and
    replay a protocol (deterministic contracts = reproducible factories).
    """

    def __init__(self) -> None:
        self.contracts: dict[str, BehavioralContract] = {}
        self.knowledge_base: list[EvolutionInsight] = []
        self._version = 0
        self._last_blueprint: ProtocolBlueprint | None = None

    @property
    def version(self) -> int:
        return self._version

    def register_contract(self, role: str, contract: BehavioralContract) -> int:
        if role != contract.role:
            raise ValueError(f"contract role '{contract.role}' != registry key '{role}'")
        self.contracts[role] = contract
        self._version += 1
        return self._version

    def evolve(self, feedback: dict[str, Any]) -> int:
        """Accumulate a validated observation and bump the protocol version."""
        insight = EvolutionInsight(
            success=bool(feedback.get("success")),
            source=str(feedback.get("source", "unknown")),
            observation=str(feedback.get("observation", "")),
            contract_role=feedback.get("contract_role"),
        )
        self.knowledge_base.append(insight)
        self._version += 1
        return self._version

    def distill(self) -> ProtocolBlueprint:
        """Deterministic knowledge-centric distillation: version + content hash.

        The hash pins the exact contract set + evidence snapshot, so a factory
        can prove "job X ran against protocol hash H" (auditability NFR).
        """
        payload = {
            "version": str(self._version),
            "contracts": {k: v.to_dict() for k, v in sorted(self.contracts.items())},
            "knowledge": [i.to_dict() for i in self.knowledge_base],
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        self._last_blueprint = ProtocolBlueprint(
            version=str(self._version),
            hash=digest,
            contracts=payload["contracts"],
            knowledge_count=len(self.knowledge_base),
            proposed_at=time.time(),
        )
        return self._last_blueprint

    def export_blueprint(self) -> dict[str, Any]:
        if self._last_blueprint is None:
            self.distill()
        assert self._last_blueprint is not None
        data = self._last_blueprint.to_dict()
        data["knowledge"] = [i.to_dict() for i in self.knowledge_base]
        return data

    def import_blueprint(self, data: dict[str, Any]) -> None:
        """Restore a pinned protocol (cross-workspace sync, replay, audit).

        Note: import does NOT bump the version.  Replaying a pinned protocol
        must be byte-identical to the source run.
        """
        self.contracts = {
            role: BehavioralContract.from_dict(contract)
            for role, contract in data["contracts"].items()
        }
        self.knowledge_base = [
            EvolutionInsight(
                success=bool(k["success"]),
                source=k["source"],
                observation=k["observation"],
                contract_role=k.get("contract_role"),
                created_at=k["created_at"],
            )
            for k in data.get("knowledge", [])
        ]
        self._version = int(data["version"])
        self._last_blueprint = ProtocolBlueprint(
            version=data["version"],
            hash=data["hash"],
            contracts=data["contracts"],
            knowledge_count=data["knowledge_count"],
            proposed_at=data["proposed_at"],
        )
