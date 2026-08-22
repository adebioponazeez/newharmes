"""L4 validation: gated protocol evolution (no silent self-modification)."""
from __future__ import annotations

from _util import raises
from protocols.meta.evolution import (
    EvolutionCandidate,
    EvolutionError,
    ProtocolEvolutionGate,
)
from protocols.meta.meta_protocol import MetaProtocol
from protocols.verification.contracts import BehavioralContract


def _gate() -> tuple[MetaProtocol, ProtocolEvolutionGate]:
    meta = MetaProtocol()
    meta.register_contract("coder", BehavioralContract(
        role="coder", preconditions=(), postconditions=({"op": "eq", "path": "ok", "value": True},)))
    return meta, ProtocolEvolutionGate(meta=meta)


def test_propose_snapshots_as_pending():
    meta, gate = _gate()
    candidate = gate.propose(label="v1", source="test")
    assert candidate.status == "pending"
    assert gate.active_hash is None
    assert len(candidate.blueprint_hash) == 16
    assert gate.pending() == [candidate]


def test_approve_promotes_to_active():
    meta, gate = _gate()
    candidate = gate.propose(label="v1")
    decided = gate.review(candidate.candidate_id, approve=True, reviewer="human",
                          notes="looks sound")
    assert decided.status == "approved"
    assert gate.active_hash == candidate.blueprint_hash
    assert gate.pending() == []
    assert len(gate.decisions()) == 1


def test_reject_never_activates():
    meta, gate = _gate()
    candidate = gate.propose(label="v1")
    gate.review(candidate.candidate_id, approve=False, reviewer="security",
                notes="insufficient evidence")
    assert gate.active_hash is None
    assert gate.candidates[candidate.candidate_id].status == "rejected"


def test_double_review_rejected():
    meta, gate = _gate()
    candidate = gate.propose(label="v1")
    gate.review(candidate.candidate_id, approve=True)
    with raises(EvolutionError, match="already decided"):
        gate.review(candidate.candidate_id, approve=False)


def test_unknown_candidate_rejected():
    meta, gate = _gate()
    with raises(EvolutionError, match="unknown candidate"):
        gate.review("ev-bogus", approve=True)


def test_auto_review_policy_gate():
    meta, gate = _gate()
    gate.propose(label="v1")
    gate.propose(label="v2")
    decided = gate.auto_review(lambda c: c.label == "v1", reviewer="policy")
    assert {d.status for d in decided} == {"approved", "rejected"}
    assert gate.active_hash == gate.candidates[decided[0].candidate_id].blueprint_hash


def test_evolution_never_mutates_protocol_itself():
    meta, gate = _gate()
    version_before = meta.version
    gate.propose(label="v1")
    assert meta.version == version_before  # snapshot only, no silent mutation
    gate.review(gate.candidates["ev-" + _first_hash(gate) + "-1"].candidate_id, approve=True)
    assert meta.version == version_before


def _first_hash(gate: ProtocolEvolutionGate) -> str:
    return next(iter(gate.candidates)).removeprefix("ev-")[:16]


def test_ledger_export_roundtrip():
    meta, gate = _gate()
    c = gate.propose(label="v1")
    gate.review(c.candidate_id, approve=True, reviewer="human")
    ledger = gate.export_ledger()
    assert ledger["active_hash"] == c.blueprint_hash
    assert any(x["status"] == "approved" for x in ledger["candidates"])


def test_candidate_hash_pins_content():
    meta, gate = _gate()
    c1 = gate.propose(label="v1")
    meta.evolve({"success": True, "source": "x", "observation": "new evidence"})
    c2 = gate.propose(label="v2")
    assert c1.blueprint_hash != c2.blueprint_hash
