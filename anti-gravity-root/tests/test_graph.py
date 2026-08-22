"""Graph engineering: stateful DAG, guards, bounded retry loop, cycle, durability."""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from _util import raises
from engine.jobstore import JobStore
from protocols.orchestration.graph import (
    Edge,
    GraphBudgetExceeded,
    GraphError,
    GraphRun,
    Node,
    StateGraph,
)


def _run(coro):
    return asyncio.run(coro)


async def _ok(value):
    async def fn(state):
        state["seen"] = state.get("seen", []) + [value]
        return {value: True}
    return fn


def test_linear_graph_executes_in_order():
    async def inc(state):
        state["n"] = state.get("n", 0) + 1
        return {"n": state["n"]}

    g = StateGraph([Node("a", fn=inc), Node("b", fn=inc), Node("done", "terminal")],
                   [Edge("a", "b"), Edge("b", "done")], start="a")
    run = _run(g.run(job_id="lin"))
    assert run.status == "completed"
    assert [s["node"] for s in run.steps] == ["a", "b", "done"]
    assert run.state["n"] == 2
    assert run.duration_ms >= 0


def test_guard_branching():
    async def verdict(state):
        return {"verdict": state.get("pass", False)}

    g = StateGraph(
        [Node("check", fn=verdict), Node("merge", "terminal"), Node("reject", "terminal")],
        [Edge("check", "merge", lambda s: s.get("verdict")),
         Edge("check", "reject", lambda s: not s.get("verdict"))],
        start="check")
    ok_run = _run(g.run(job_id="g1", initial_state={"pass": True}))
    assert ok_run.status == "completed" and ok_run.state["verdict"] is True
    bad_run = _run(g.run(job_id="g2", initial_state={"pass": False}))
    assert bad_run.status == "completed"
    assert bad_run.steps[-1]["node"] == "reject"


def test_bounded_retry_loop_then_success():
    async def attempt(state):
        n = state.get("attempts", 0) + 1
        return {"attempts": n, "solved": n >= 2}

    g = StateGraph(
        [Node("try", fn=attempt), Node("replan", "task"), Node("done", "terminal"),
         Node("fail", "terminal")],
        [Edge("try", "done", lambda s: s.get("solved", False)),
         Edge("try", "replan", lambda s: not s.get("solved", False)),
         Edge("replan", "try"),
         Edge("try", "fail", lambda s: s.get("attempts", 0) >= 5)],
        start="try", max_steps=20)
    run = _run(g.run(job_id="retry"))
    assert run.status == "completed"
    assert run.state["attempts"] == 2
    assert run.steps[-1]["node"] == "done"


def test_cycle_detection_caps_runaway_loop():
    async def loop_fn(state):
        return {"tick": state.get("tick", 0) + 1}

    g = StateGraph(
        [Node("loop", fn=loop_fn), Node("end", "terminal")],
        [Edge("loop", "loop"), Edge("loop", "end")],
        start="loop", max_node_repeats=3)
    run = _run(g.run(job_id="cyc"))
    assert run.status == "cycle"
    assert "visited 4x" in run.error


def test_step_budget_exceeded():
    async def tick(state):
        return {"t": state.get("t", 0) + 1}

    g = StateGraph([Node("t", fn=tick)],
                   [Edge("t", "t")], start="t", max_steps=5,
                   max_node_repeats=20)
    run = _run(g.run(job_id="budget"))
    assert run.status == "budget_exceeded"


def test_guard_exception_fails_closed():
    async def mk(state):
        return {"x": 1}

    def broken_guard(state):
        raise RuntimeError("guard blew up")

    g = StateGraph(
        [Node("a", fn=mk), Node("safe", "terminal"), Node("reject", "terminal")],
        [Edge("a", "safe", broken_guard), Edge("a", "reject", lambda s: True)],
        start="a")
    run = _run(g.run(job_id="gc"))
    assert run.steps[-1]["node"] == "reject"  # guard exception takes the else path


def test_graph_validates_bad_edges():
    with raises(GraphError, match="unknown node"):
        StateGraph([Node("a", fn=lambda s: asyncio.sleep(0))],
                   [Edge("a", "missing")], start="a")


def test_durable_graph_journals_to_jobstore():
    with tempfile.TemporaryDirectory() as d:
        store = JobStore(Path(d) / "g.db")
        async def inc(state):
            state["n"] = state.get("n", 0) + 1
            return {"n": state["n"]}

        g = StateGraph(
            [Node("a", fn=inc), Node("b", fn=inc), Node("done", "terminal")],
            [Edge("a", "b"), Edge("b", "done")], start="a", store=store)
        run = _run(g.run(job_id="durable-graph"))
        kinds = {ev["kind"] for ev in store.events("durable-graph")}
        assert "graph.node" in kinds and "graph.end" in kinds
        assert kinds == {"job.created", "graph.node", "graph.end"}
        assert store.events("durable-graph")[0]["kind"] == "job.created"


def test_canonical_factory_graph():
    """The factory graph realises: plan -> specialists -> verify -> merge/reject."""
    async def plan(s):
        return {"plan": {"target": "src/x.py"}}
    async def spec(s):
        return {"done": s.get("done", []) + [s.get("__node__")]}
    async def verify(s):
        return {"verdict": s.get("pass", True)}

    handlers = {"plan": plan, "architect": spec, "coder": spec, "tester": spec,
                "security": spec, "verify": verify,
                # retry omitted: the graph's default handler increments retries
                }
    g = StateGraph.factory_pipeline_graph(handlers)
    desc = g.describe()
    assert desc["start"] == "plan"
    assert {e["src"] + "->" + e["dst"] for e in desc["edges"]} >= {
        "plan->architect", "security->verify", "verify->merge", "retry->plan"}
    run = _run(g.run(job_id="fac", initial_state={"pass": True}))
    assert run.status == "completed"
    assert run.steps[-1]["node"] == "merge"
    # verify-fail graph rejects after bounded retry
    bad = _run(g.run(job_id="fac2", initial_state={"pass": False}))
    assert bad.steps[-1]["node"] == "reject"
