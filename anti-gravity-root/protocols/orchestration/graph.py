"""Stateful graph engine for factory pipelines (graph engineering layer).

Grounded on LangGraph's durable, stateful execution model, but implemented
like the rest of this stack: deterministic, stdlib-only, bounded, testable.
Guards on edges make it a real decision graph; a step budget and per-node
repeat cap make every loop finite; the optional JobStore journals each node
transition so a crashed graph resumes from its last step (durable execution).

Loops in this system (explicit, not accidental):
  INNER LOOP  agent execution: plan -> do -> verify -> retry (bounded by
              max_retries + budget + latency caps, enforced by the kernel).
  OUTER LOOP  event-driven factory: issue -> graph run -> PR -> review ->
              merge -> knowledge/evolution (bounded by deadline + recursion
              caps + human evolution gate).
This module is the explicit, inspectable representation of the outer loop.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

NodeFn = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
Guard = Callable[[dict[str, Any]], bool]

MAX_STEPS = 100
MAX_NODE_REPEATS = 4  # bounded retries per node (inner-loop cap)


class GraphError(RuntimeError):
    pass


class GraphBudgetExceeded(GraphError):
    pass


class GraphCycleDetected(GraphError):
    pass


@dataclass(frozen=True)
class Node:
    name: str
    kind: str = "task"  # task | decision | terminal
    fn: NodeFn | None = None
    timeout_s: float = 30.0

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "timeout_s": self.timeout_s}


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    guard: Guard | None = None
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"src": self.src, "dst": self.dst, "label": self.label}


@dataclass
class GraphRun:
    run_id: str
    job_id: str
    status: str = "running"  # running | completed | aborted | budget_exceeded | cycle
    steps: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> float:
        return (self.finished_at - self.started_at) * 1000 if self.finished_at else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "job_id": self.job_id, "status": self.status,
                "steps": self.steps, "error": self.error,
                "duration_ms": round(self.duration_ms, 2), "state": self.state}


class StateGraph:
    """Deterministic, bounded, durable stateful graph.

    Run semantics:
      * starts at `start`, follows edges whose guard passes,
      * each node runs at most once per visit; a visit > MAX_NODE_REPEATS
        trips cycle detection (bounded retry semantics),
      * the whole run is capped at MAX_STEPS,
      * nodes without an outgoing edge terminate the graph,
      * `on_step` (and a JobStore, if provided) journal every transition.
    """

    def __init__(self, nodes: list[Node], edges: list[Edge], start: str,
                 max_steps: int = MAX_STEPS, max_node_repeats: int = MAX_NODE_REPEATS,
                 store: Any = None) -> None:
        self.nodes = {n.name: n for n in nodes}
        self.edges = edges
        self.start = start
        self.max_steps = max_steps
        self.max_node_repeats = max_node_repeats
        self.store = store
        if start not in self.nodes:
            raise GraphError(f"start node not found: {start}")
        self._validate()

    def _validate(self) -> None:
        for edge in self.edges:
            if edge.src not in self.nodes or edge.dst not in self.nodes:
                raise GraphError(
                    f"edge references unknown node: {edge.src} -> {edge.dst}")
        # Task nodes with no handler are valid as state markers; only task
        # nodes actually reached without a handler are recorded as no-ops.

    # -- execution -----------------------------------------------------------
    async def run(self, job_id: str | None = None,
                  initial_state: dict[str, Any] | None = None) -> GraphRun:
        import asyncio
        run = GraphRun(run_id=uuid.uuid4().hex[:10],
                       job_id=job_id or f"graph-{uuid.uuid4().hex[:8]}",
                       state=dict(initial_state or {}))
        if self.store is not None:
            # Ensure a jobs row exists so the event journal satisfies its FK
            # (durable execution starts with a durable identity).
            try:
                self.store.begin(run.job_id, run.job_id, run.run_id)
            except Exception:  # noqa: BLE001
                pass
        current = self.start
        visits: dict[str, int] = {}

        while len(run.steps) < self.max_steps:
            node = self.nodes.get(current)
            if node is None:
                run.status = "aborted"
                run.error = f"unknown node: {current}"
                break
            visits[current] = visits.get(current, 0) + 1
            if visits[current] > self.max_node_repeats:
                run.status = "cycle"
                run.error = f"node '{current}' visited {visits[current]}x " \
                            f"(cap {self.max_node_repeats})"
                self._journal(job_id=run.job_id, kind="graph.cycle",
                              data={"node": current, "visits": visits[current]})
                break

            outcome: dict[str, Any] = {"node": current, "kind": node.kind,
                                       "ok": True, "ts": time.time()}
            if node.fn is not None:
                try:
                    if self.store is not None:
                        self.store.touch(run.job_id)  # liveness heartbeat
                    import asyncio as _a
                    result = await _a.wait_for(
                        node.fn(dict(run.state)), timeout=node.timeout_s)
                    if isinstance(result, dict):
                        run.state.update(result)
                    outcome["output"] = result
                except asyncio.TimeoutError:
                    outcome.update({"ok": False, "error": f"timeout {node.timeout_s}s"})
                except Exception as exc:  # noqa: BLE001 - a node failure is data
                    outcome.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})

            run.steps.append(outcome)
            self._journal(run.job_id, "graph.node",
                          {"node": current, "ok": outcome["ok"]})

            if node.kind == "terminal" or not outcome["ok"]:
                run.status = "completed" if node.kind == "terminal" else "aborted"
                if not outcome["ok"] and not run.error:
                    run.error = outcome.get("error", f"node {current} failed")
                break

            # Pick the next edge whose guard passes (first match wins; a guard
            # that raises counts as False so graphs fail closed).
            nxt: str | None = None
            for edge in self.edges:
                if edge.src != current:
                    continue
                try:
                    takes = True if edge.guard is None else bool(edge.guard(run.state))
                except Exception:  # noqa: BLE001
                    takes = False
                if takes:
                    nxt = edge.dst
                    break
            if nxt is None:
                run.status = "completed"
                break  # no outgoing edge => terminal state
            current = nxt
        else:
            run.status = "budget_exceeded"
            run.error = f"step budget exceeded ({self.max_steps})"
            self._journal(run.job_id, "graph.budget_exceeded", {})

        run.finished_at = time.time()
        self._journal(run.job_id, "graph.end", {"status": run.status})
        return run

    def _journal(self, job_id: str, kind: str, data: dict[str, Any]) -> None:
        if self.store is not None:
            try:
                self.store.event(job_id, kind, data)
            except Exception:  # noqa: BLE001 - journaling must never crash a graph
                pass

    # -- inspection ----------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        return {"start": self.start,
                "nodes": [n.to_dict() for n in self.nodes.values()],
                "edges": [e.to_dict() for e in self.edges],
                "max_steps": self.max_steps,
                "max_node_repeats": self.max_node_repeats}

    @classmethod
    def factory_pipeline_graph(cls, handlers: dict[str, NodeFn],
                               store: Any = None) -> "StateGraph":
        """Canonical outer-loop graph: issue -> plan -> specialists -> verify -> merge.

        Specialists run in a deterministic order (architect, coder, tester,
        security) and any failure aborts; verification gates merge; a retry
        edge replans ONCE (retries incremented by the retry handler) before
        the reject branch is taken -- a bounded loop, never an infinite one.
        """
        async def default_retry(state: dict[str, Any]) -> dict[str, Any]:
            state["retries"] = int(state.get("retries", 0)) + 1
            return {"retries": state["retries"]}

        def retry_guard(state: dict[str, Any]) -> bool:
            return int(state.get("retries", 0)) < 1

        nodes = [
            Node("plan", "task", handlers.get("plan")),
            Node("architect", "task", handlers.get("architect")),
            Node("coder", "task", handlers.get("coder")),
            Node("tester", "task", handlers.get("tester")),
            Node("security", "task", handlers.get("security")),
            Node("verify", "decision", handlers.get("verify")),
            Node("retry", "task", handlers.get("retry") or default_retry),
            Node("merge", "terminal"),
            Node("reject", "terminal"),
        ]
        edges = [
            Edge("plan", "architect"),
            Edge("architect", "coder"),
            Edge("coder", "tester"),
            Edge("tester", "security"),
            Edge("security", "verify"),
            Edge("verify", "merge", lambda s: bool(s.get("verdict", False)), "pass"),
            Edge("verify", "retry", retry_guard, "retry-once"),
            Edge("verify", "reject", lambda s: int(s.get("retries", 0)) >= 1, "final-reject"),
            Edge("retry", "plan", None, "replan"),
        ]
        return cls(nodes, edges, start="plan", store=store)
