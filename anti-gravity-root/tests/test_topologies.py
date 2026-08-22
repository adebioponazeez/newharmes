"""L5 validation: topology engine (supervisor/hierarchical/swarm/pipeline/consensus)."""
from __future__ import annotations

import asyncio

from engine.kernel import KernelEngine
from protocols.orchestration.topologies import (
    DefaultTopologyBackend,
    Topology,
    TopologyEngine,
)


def _run(coro):
    return asyncio.run(coro)


def _engine(**backend_kwargs) -> TopologyEngine:
    return TopologyEngine(kernel=KernelEngine(), backend=DefaultTopologyBackend(**backend_kwargs))


def test_supervisor_passes_and_traces():
    e = _engine()
    run = _run(e.run(Topology.SUPERVISOR, {"id": "sup-1"}))
    assert run.verdict is True
    assert run.verdict_reason == "all stages passed"
    roles = {x.role for x in run.executions}
    assert "manager" in roles and "verifier" in roles
    assert len(run.executions) == 6  # plan + 4 workers + verify
    assert any(ev["event"] == "topology.end" for ev in e.tracer.events)


def test_supervisor_fails_closed_on_bad_worker():
    e = _engine(fail_roles={"coder": [0]})
    run = _run(e.run(Topology.SUPERVISOR, {"id": "sup-2"}))
    assert run.verdict is False
    assert not run.executions[-1].ok or "failed" in run.verdict_reason


def test_hierarchical_passes():
    e = _engine()
    run = _run(e.run(Topology.HIERARCHICAL, {"id": "hier-1"}))
    assert run.verdict is True
    nodes = {x.node for x in run.executions}
    assert {"plan", "lead", "worker-coder", "worker-tester", "worker-security", "verify"} <= nodes


def test_hierarchical_fails_when_lead_fails():
    e = _engine(fail_roles={"architect": [0]})
    run = _run(e.run(Topology.HIERARCHICAL, {"id": "hier-2"}))
    assert run.verdict is False


def test_swarm_quorum_majority():
    e = _engine(fail_roles={"coder": [2]})  # 1 of 3 fails -> majority passes
    run = _run(e.run(Topology.SWARM, {"id": "swarm-1"}, workers=3))
    assert run.verdict is True
    assert run.ok_count == 2
    assert run.quorum == 2


def test_swarm_fails_when_quorum_missed():
    e = _engine(fail_roles={"coder": [0, 1]})  # 2 of 3 fail -> quorum missed
    run = _run(e.run(Topology.SWARM, {"id": "swarm-2"}, workers=3))
    assert run.verdict is False
    assert run.ok_count == 1


def test_pipeline_sequential_aborts_on_failure():
    e = _engine(fail_roles={"tester": [0]})
    run = _run(e.run(Topology.PIPELINE, {"id": "pipe-1"}))
    assert run.verdict is False
    assert "tester" in run.verdict_reason
    # tester failure stops the chain: no security/verifier execution
    assert "security" not in {x.role for x in run.executions}


def test_consensus_requires_quorum_and_judge():
    e = _engine(fail_roles={"coder": [1]})
    run = _run(e.run(Topology.CONSENSUS, {"id": "con-1"}, workers=4))
    assert run.verdict is True
    assert run.executions[-1].node == "judge"


def test_all_topologies_respect_kernel_gate_and_metrics():
    e = _engine()
    for topo in Topology:
        _run(e.run(topo, {"id": f"t-{topo.value}"}, workers=2))
    snap = e.metrics.snapshot()
    assert any(k.startswith("counter:topology.runs.") for k in snap)
    assert e.kernel.audit  # every node decision audited


def test_budget_caps_apply_inside_topology():
    class SpendyBackend(DefaultTopologyBackend):
        async def execute(self, role, task, stage_input=None, agent_index=0):
            res = await super().execute(role, task, stage_input, agent_index)
            if role == "coder":
                res = dict(res)
                res["tokens"] = 99_999_999
            return res

    e = TopologyEngine(kernel=KernelEngine(), backend=SpendyBackend())
    run = _run(e.run(Topology.PIPELINE, {"id": "budget-1"}))
    assert run.verdict is False
    assert any("budget breach" in x.error for x in run.executions)
