"""L7 validation: recursive meta-factory + Terminus bridge + agent factory."""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from _util import raises, workspace
from engine.knowledge import KnowledgeStore
from factories.agent_factory.agent_factory import AgentFactory, AgentSpec
from factories.codegen.software_factory import DryRunBackend
from factories.meta_factory.meta_factory import MetaFactory
from factories.meta_factory.terminus_bridge import BridgeError, TerminusBridge
from protocols.meta.meta_protocol import MetaProtocol
from protocols.verification.contracts import BehavioralContract


def _run(coro):
    return asyncio.run(coro)


# -- MetaFactory -------------------------------------------------------------
def test_recursive_factory_merges_with_children():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=2, max_fanout=2)
        issue = {"id": "root", "desc": "build platform",
                 "subtasks": [
                     {"id": "kernel", "desc": "scheduler"},
                     {"id": "protocols", "desc": "contracts"},
                 ]}
        run = _run(mf.run(issue))
        assert run.status == "merged"
        assert len(run.children) == 2
        assert all(c.status in ("merged",) for c in run.children)
        assert run.knowledge_recorded == 2
        assert run.protocol_hash
        assert mf.metrics.snapshot()["counter:meta_factory.runs.merged"] >= 3
        # shared knowledge persists across the recursion
        assert mf.knowledge.stats()["entries"] >= 2


def test_depth_cap_prevents_unbounded_recursion():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=1, max_fanout=2)
        issue = {"id": "root", "desc": "x",
                 "subtasks": [{"id": "a", "desc": "1",
                               "subtasks": [{"id": "deep", "desc": "2"}]}]}
        run = _run(mf.run(issue))
        assert run.status == "merged"
        assert len(run.children) == 1
        assert run.children[0].notes and any("depth_capped" in n for n in run.children[0].notes)


def test_cycle_detection_records_error_not_infinite_loop():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=3, max_fanout=2)
        issue = {"id": "root", "desc": "x", "subtasks": [{"id": "loop", "desc": "y",
                                                          "subtasks": [{"id": "root", "desc": "z"}]}]}
        run = _run(mf.run(issue))
        # parent merges; the cyclic branch is contained as a recorded error
        assert run.status == "partial"
        nested = run.children[0].children[0]
        assert nested.status == "error"
        assert "cycle detected" in nested.error


def test_evolution_candidates_stay_pending_without_reviewer():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=1)
        run = _run(mf.run({"id": "root", "desc": "x"}))
        # pending candidates: no silent activation
        assert all(c["status"] == "pending" for c in run.evolution)
        assert run.evolution and run.evolution[0]["status"] == "pending"


def test_reviewer_gate_activates_approved_blueprint():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=1)
        run = _run(mf.run({"id": "root", "desc": "x"},
                          reviewer=lambda c: c.blueprint_hash.startswith("fcd8")))
        assert run.evolution[-1]["status"] == "approved"


def test_isolated_workspaces_per_branch():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=2, max_fanout=2)
        run = _run(mf.run({"id": "root", "desc": "x",
                           "subtasks": [{"id": "a", "desc": "1"}, {"id": "b", "desc": "2"}]}))
        paths = {c.workspace for c in run.children}
        assert len(paths) == 2
        assert all("spawn" in p for p in paths), "children nest under parent spawn/"
        assert any("/a-" in p for p in paths) and any("/b-" in p for p in paths)


# -- TerminusBridge ----------------------------------------------------------
def _meta(hash_seed: str) -> MetaProtocol:
    meta = MetaProtocol()
    meta.register_contract("coder", BehavioralContract(
        role="coder", preconditions=(), postconditions=({"op": "eq", "path": "ok", "value": True},)))
    meta.evolve({"success": True, "source": hash_seed, "observation": hash_seed * 4})
    return meta


def test_bridge_publish_pull_roundtrip():
    with workspace(Path(".")) as tmp:
        bridge = TerminusBridge(root=tmp / "terminus-bridge")
        src = _meta("alpha")
        bridge.publish("ws-1", src)
        assert bridge.pull("ws-1", MetaProtocol()) is True
        with raises(BridgeError, match="unknown workspace"):
            bridge.pull("ws-missing", MetaProtocol())


def test_bridge_conflict_detected_and_resolved():
    with workspace(Path(".")) as tmp:
        bridge = TerminusBridge(root=tmp / "terminus-bridge")
        bridge.publish("ws-1", _meta("alpha"))
        record = bridge.publish("ws-1", _meta("beta"))  # divergent knowledge
        assert record.status == "conflict"
        assert record.prev_hash is not None
        assert len(bridge.conflicts()) == 1
        # pull is blocked until resolved
        with raises(BridgeError, match="unresolved conflict"):
            bridge.pull("ws-1", MetaProtocol())
        # resolution must pick an existing hash
        with raises(BridgeError, match="chosen hash"):
            bridge.resolve("ws-1", "bogus", reviewer="r")
        bridge.resolve("ws-1", record.prev_hash, reviewer="terminus-architect")
        assert bridge.conflicts() == []
        target = MetaProtocol()
        assert bridge.pull("ws-1", target) is True
        assert target.distill().hash == record.prev_hash


def test_bridge_ledger_persists_across_instances():
    with workspace(Path(".")) as tmp:
        bridge1 = TerminusBridge(root=tmp / "terminus-bridge")
        bridge1.publish("ws-1", _meta("gamma"))
        bridge2 = TerminusBridge(root=tmp / "terminus-bridge")
        assert bridge2.records()[0].workspace_id == "ws-1"
        assert bridge2.pull("ws-1", MetaProtocol()) is True


def test_meta_factory_bridges_child_protocols():
    with workspace(Path(".")) as tmp:
        mf = MetaFactory(root=tmp, backend=DryRunBackend(), max_depth=2, max_fanout=2)
        _run(mf.run({"id": "root", "desc": "x",
                     "subtasks": [{"id": "sub", "desc": "y"}]}))
        records = [r for r in mf.bridge.records() if r.workspace_id.endswith("@") or True]
        assert len(records) >= 2  # parent + child published
        assert all(r.status in ("published", "conflict") for r in records)


# -- AgentFactory (L6) -------------------------------------------------------
def test_agent_factory_mints_gated_teams():
    with workspace(Path(".")) as tmp:
        af = AgentFactory()
        team = af.team({"architect": ["arch-1"], "coder": ["code-1", "code-2"],
                        "verifier": ["rev-1"]})
        assert set(team) == {"architect", "coder", "verifier"}
        assert all(a.token.is_valid(a.token.issued_at + 10) for a in team["coder"])
        assert all(not a.token.is_valid(a.token.expires_at) for a in team["coder"])
        # default-deny: verifier cannot write
        with raises(Exception, match="denied"):
            af.call(team["verifier"][0], "workspace.write.scoped")


def test_agent_factory_rejects_unknown_role_and_blank_name():
    af = AgentFactory()
    spec = AgentSpec(name="rogue", role="god")
    with raises(__import__("engine.policy", fromlist=["PolicyError"]).PolicyError):
        spec.validate(af.policy)
    with raises(ValueError, match="name required"):
        af.instantiate(AgentSpec(name="  ", role="coder"))


def test_agent_factory_roles_come_from_policy():
    af = AgentFactory()
    assert set(af.available_roles()) == {"manager", "architect", "coder", "tester", "security", "verifier"}
