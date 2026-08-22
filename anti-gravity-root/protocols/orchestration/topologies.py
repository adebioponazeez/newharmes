"""Topology engine (L5): supervisor, hierarchical, swarm, pipeline, consensus.

Grounded on: LangGraph-style stateful graphs, CrewAI crews, Qualixar OS's
topology builder + consensus judges (patterns only - its metrics are
self-reported and excluded), and agent-OS orchestration literature.  Every
topology routes each agent through the kernel gate (default-deny, budgets,
traces), so a topology can never bypass policy.  Deterministic backend makes
the engine testable without LLMs.
"""
from __future__ import annotations

import asyncio
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable

from engine.kernel import KernelEngine, KernelError
from observability.metrics import Metrics
from observability.traces import Tracer

LATENCY_CLASS = "SRT"


class Topology(str, Enum):
    SUPERVISOR = "supervisor"
    HIERARCHICAL = "hierarchical"
    SWARM = "swarm"
    PIPELINE = "pipeline"
    CONSENSUS = "consensus"


@dataclass
class ExecutionRecord:
    node: str
    role: str
    ok: bool
    tokens: int
    cost_usd: float
    wall_ms: int
    output: dict[str, Any]
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "node": self.node, "role": self.role, "ok": self.ok,
            "tokens": self.tokens, "cost_usd": round(self.cost_usd, 4),
            "wall_ms": self.wall_ms, "output": self.output, "error": self.error,
        }


@dataclass
class TopologyRun:
    topology: Topology
    run_id: str
    trace_id: str
    verdict: bool
    verdict_reason: str
    executions: list[ExecutionRecord] = field(default_factory=list)
    quorum: int | None = None
    ok_count: int | None = None
    total_tokens: int = 0
    total_cost_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "topology": self.topology.value, "run_id": self.run_id,
            "trace_id": self.trace_id, "verdict": self.verdict,
            "verdict_reason": self.verdict_reason,
            "executions": [e.to_dict() for e in self.executions],
            "quorum": self.quorum, "ok_count": self.ok_count,
            "total_tokens": self.total_tokens,
            "total_cost_usd": round(self.total_cost_usd, 4),
        }


class TopologyBackend(ABC):
    """Pluggable agent executor (swap for a live model/MCP/A2A backend)."""

    @abstractmethod
    async def execute(self, role: str, task: dict[str, Any],
                      stage_input: dict[str, Any] | None = None,
                      agent_index: int = 0) -> dict[str, Any]:
        """Return {'ok': bool, 'tokens': int, 'cost_usd': float, 'output': {...}}."""


class DefaultTopologyBackend(TopologyBackend):
    """Deterministic backend with injectable failures, for tests and simulation."""

    def __init__(self, fail_roles: dict[str, list[int]] | None = None,
                 run_seconds: float = 0.0) -> None:
        self.fail_roles = fail_roles or {}
        self.run_seconds = run_seconds

    async def execute(self, role: str, task: dict[str, Any],
                      stage_input: dict[str, Any] | None = None,
                      agent_index: int = 0) -> dict[str, Any]:
        if self.run_seconds:
            await asyncio.sleep(self.run_seconds)
        ok = agent_index not in self.fail_roles.get(role, [])
        base = {"tokens": 100 + agent_index * 50, "cost_usd": 0.01 + 0.005 * agent_index}
        if role == "manager":
            return {"ok": ok, **base, "output": {"plan": ["build", "test", "review"], "ready": True}}
        if role == "architect":
            return {"ok": ok, **base, "output": {"design": f"design-{agent_index}", "ready": True}}
        if role == "coder":
            return {"ok": ok, **base, "output": {"code": f"code-{agent_index}", "ready": True}}
        if role == "tester":
            return {"ok": ok, **base, "output": {"tests": f"tests-{agent_index}", "passed": ok}}
        if role == "security":
            return {"ok": ok, **base, "output": {"audit": "clean" if ok else "findings"}}
        if role == "verifier":
            return {"ok": ok, **base, "output": {"verdict": "approved" if ok else "rejected"}}
        raise ValueError(f"unknown role: {role}")


class TopologyEngine:
    def __init__(self, kernel: KernelEngine | None = None,
                 backend: TopologyBackend | None = None,
                 tracer: Tracer | None = None,
                 metrics: Metrics | None = None) -> None:
        self.kernel = kernel or KernelEngine(tracer=tracer, metrics=metrics)
        self.backend = backend or DefaultTopologyBackend()
        self.tracer = tracer or self.kernel.tracer
        self.metrics = metrics or self.kernel.metrics

    async def run(self, topology: Topology, task: dict[str, Any],
                  workers: int = 3, quorum_ratio: float = 0.6) -> TopologyRun:
        run = TopologyRun(
            topology=topology, run_id=uuid.uuid4().hex[:10],
            trace_id=self.tracer.new_trace_id(), verdict=False,
            verdict_reason="not evaluated",
        )
        self.tracer.emit("topology.start", trace_id=run.trace_id,
                         run_id=run.run_id, topology=topology.value, workers=workers)

        if topology == Topology.SUPERVISOR:
            await self._supervisor(run, task)
        elif topology == Topology.HIERARCHICAL:
            await self._hierarchical(run, task)
        elif topology == Topology.SWARM:
            await self._swarm(run, task, workers, quorum_ratio)
        elif topology == Topology.PIPELINE:
            await self._pipeline(run, task)
        elif topology == Topology.CONSENSUS:
            await self._consensus(run, task, workers, quorum_ratio)
        else:
            run.verdict_reason = f"unknown topology: {topology}"

        run.total_tokens = sum(e.tokens for e in run.executions)
        run.total_cost_usd = sum(e.cost_usd for e in run.executions)
        self.metrics.inc(f"topology.runs.{topology.value}", labels={"verdict": str(run.verdict)})
        self.tracer.emit("topology.end", trace_id=run.trace_id, run_id=run.run_id,
                         topology=topology.value, verdict=run.verdict,
                         reason=run.verdict_reason, executions=len(run.executions))
        return run

    # -- topologies ----------------------------------------------------------
    async def _supervisor(self, run: TopologyRun, task: dict[str, Any]) -> None:
        plan = await self._exec(run, "manager", "plan")
        workers = ["architect", "coder", "tester", "security"]
        results = await asyncio.gather(*[
            self._exec(run, role, role, stage_input=plan.output if plan.ok else None)
            for role in workers
        ])
        verify = await self._exec(run, "verifier", "verify",
                                  stage_input=_aggregate(list(results) + [plan]))
        ok = plan.ok and all(r.ok for r in results) and verify.ok
        run.verdict = ok
        run.verdict_reason = "all stages passed" if ok else "one or more stages failed"

    async def _hierarchical(self, run: TopologyRun, task: dict[str, Any]) -> None:
        plan = await self._exec(run, "manager", "plan")
        lead = await self._exec(run, "architect", "lead",
                                stage_input=plan.output if plan.ok else None)
        workers = ["coder", "tester", "security"]
        results = await asyncio.gather(*[
            self._exec(run, role, f"worker-{role}",
                       stage_input=_merge(plan.output, lead.output) if (plan.ok and lead.ok) else None)
            for role in workers
        ])
        verify = await self._exec(run, "verifier", "verify",
                                  stage_input=_aggregate(list(results) + [plan, lead]))
        ok = plan.ok and lead.ok and all(r.ok for r in results) and verify.ok
        run.verdict = ok
        run.verdict_reason = "hierarchy passed" if ok else "hierarchy stage failed"

    async def _swarm(self, run: TopologyRun, task: dict[str, Any], n: int,
                     ratio: float) -> None:
        quorum = max(1, -(-n // 2))  # majority
        run.quorum = quorum
        results = await asyncio.gather(*[
            self._exec(run, "coder", f"worker-{i}", agent_index=i) for i in range(n)
        ])
        ok_count = sum(1 for r in results if r.ok)
        run.ok_count = ok_count
        verify = await self._exec(run, "verifier", "judge",
                                  stage_input={"workers": [r.output for r in results],
                                               "ok_count": ok_count, "quorum": quorum})
        run.verdict = ok_count >= quorum and verify.ok
        run.verdict_reason = f"quorum met ({ok_count}/{quorum})" if run.verdict \
            else f"quorum missed ({ok_count}/{quorum})"

    async def _pipeline(self, run: TopologyRun, task: dict[str, Any]) -> None:
        stages = ["architect", "coder", "tester", "security", "verifier"]
        stage_input: dict[str, Any] | None = None
        for stage_no, role in enumerate(stages):
            rec = await self._exec(run, role, f"stage-{stage_no}", stage_input=stage_input)
            if not rec.ok:
                run.verdict_reason = f"pipeline stage {role} failed"
                return
            stage_input = rec.output
        run.verdict = True
        run.verdict_reason = "all pipeline stages passed"

    async def _consensus(self, run: TopologyRun, task: dict[str, Any], n: int,
                         ratio: float) -> None:
        quorum = max(1, round(n * ratio))
        run.quorum = quorum
        roles = ["architect", "coder", "security", "tester"][:min(n, 4)]
        results = await asyncio.gather(*[
            self._exec(run, roles[i % len(roles)], f"consensus-{i}", agent_index=i)
            for i in range(n)
        ])
        ok_count = sum(1 for r in results if r.ok)
        run.ok_count = ok_count
        judge = await self._exec(run, "verifier", "judge",
                                 stage_input={"workers": [r.output for r in results],
                                              "ok_count": ok_count, "quorum": quorum})
        run.verdict = ok_count >= quorum and judge.ok
        run.verdict_reason = f"consensus reached ({ok_count}/{quorum})" if run.verdict \
            else f"consensus not reached ({ok_count}/{quorum})"

    # -- kernel-gated execution ---------------------------------------------
    async def _exec(self, run: TopologyRun, role: str, node: str,
                    stage_input: dict[str, Any] | None = None,
                    agent_index: int = 0) -> ExecutionRecord:
        agent_id = f"topo:{run.run_id}:{node}"
        token = self.kernel.register(agent_id, role)

        async def work() -> tuple[int, float, dict[str, Any]]:
            res = await self.backend.execute(role, {"task": run.topology.value},
                                             stage_input, agent_index)
            return int(res.get("tokens", 0)), float(res.get("cost_usd", 0.0)), res

        self.tracer.emit("topology.node.start", trace_id=run.trace_id,
                         run_id=run.run_id, node=node, role=role)
        try:
            result, tracker = await self.kernel.schedule_async(agent_id, token, LATENCY_CLASS, work)
            rec = ExecutionRecord(
                node=node, role=role, ok=bool(result.get("ok")),
                tokens=tracker.tokens_used, cost_usd=tracker.cost_usd,
                wall_ms=tracker.wall_ms, output=result.get("output", {}),
            )
        except KernelError as exc:
            rec = ExecutionRecord(node=node, role=role, ok=False, tokens=0,
                                  cost_usd=0.0, wall_ms=0, output={}, error=str(exc))
        run.executions.append(rec)
        self.tracer.emit("topology.node.end", trace_id=run.trace_id, run_id=run.run_id,
                         node=node, ok=rec.ok, error=rec.error)
        return rec


def _merge(*dicts: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for d in dicts:
        if d:
            out.update(d)
    return out


def _aggregate(records: list[ExecutionRecord]) -> dict[str, Any]:
    return {"nodes": [r.output for r in records], "all_ok": all(r.ok for r in records)}
