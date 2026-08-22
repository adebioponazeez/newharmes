"""Meta-Factory (L7): bounded recursive factories that spawn factories.

Grounded on:
  * MetaSkill-Evolve (arXiv:2607.05297) -- recursive self-improvement is
    BOUNDED and the improvement operator is a first-class object;
  * knowledge-centric self-improvement (arXiv:2607.19592) -- agents are
    disposable; the persistent object is the shared knowledge base;
  * "workspace isolation + aggregator" software-factory practice.

Safety invariants (all tested):
  * RECURSION DEPTH CAP (default 3) -- deeper subtasks are recorded as
    `depth_capped`, never spawned;
  * FANOUT CAP (default 4) -- bounded branching;
  * CYCLE DETECTION -- an issue appearing twice in its own ancestry is
    rejected and recorded as an error, never re-entered;
  * EVOLUTION GATE -- every child run proposes a protocol candidate; without a
    reviewer it stays pending (NFR-GOV-01: no silent self-modification);
  * ISOLATION -- each spawned factory gets its own workspace tree and kernel
    (own budget); shared state is knowledge + metrics + bridge only.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from engine.kernel import KernelEngine
from engine.knowledge import KnowledgeStore
from factories.codegen.software_factory import (
    DryRunBackend,
    FactoryBackend,
    JobReport,
    SoftwareFactory,
    UnsafeJobError,
    _safe_slug,
)
from factories.meta_factory.terminus_bridge import TerminusBridge
from observability.metrics import Metrics
from observability.traces import Tracer
from protocols.meta.evolution import EvolutionCandidate, ProtocolEvolutionGate
from protocols.meta.registry import EvolutionRegistry

MAX_DEPTH = 3
MAX_FANOUT = 4


class MetaFactoryError(RuntimeError):
    pass


class RecursionDepthExceeded(MetaFactoryError):
    pass


class CycleDetected(MetaFactoryError):
    pass


@dataclass
class MetaRun:
    run_id: str
    issue_id: str
    depth: int
    chain: tuple[str, ...]
    status: str  # merged | partial | aborted | error | depth_capped
    job_report: dict[str, Any] = field(default_factory=dict)
    children: list["MetaRun"] = field(default_factory=list)
    protocol_hash: str = ""
    evolution: list[dict[str, Any]] = field(default_factory=list)
    knowledge_recorded: int = 0
    cost_usd: float = 0.0
    workspace: str = ""
    error: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "issue_id": self.issue_id,
            "depth": self.depth,
            "chain": list(self.chain),
            "status": self.status,
            "job_report": self.job_report,
            "children": [c.to_dict() for c in self.children],
            "protocol_hash": self.protocol_hash,
            "evolution": self.evolution,
            "knowledge_recorded": self.knowledge_recorded,
            "cost_usd": round(self.cost_usd, 4),
            "workspace": self.workspace,
            "error": self.error,
            "notes": self.notes,
        }


class MetaFactory:
    def __init__(
        self,
        root: str | Path = "workspaces",
        backend: FactoryBackend | None = None,
        knowledge: KnowledgeStore | None = None,
        bridge: TerminusBridge | None = None,
        metrics: Metrics | None = None,
        tracer: Tracer | None = None,
        max_depth: int = MAX_DEPTH,
        max_fanout: int = MAX_FANOUT,
        registry: EvolutionRegistry | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.backend = backend or DryRunBackend()
        self.metrics = metrics or Metrics()
        self.tracer = tracer or Tracer()
        self.knowledge = knowledge or KnowledgeStore(path=self.root / "knowledge" / "kb.jsonl")
        self.bridge = bridge or TerminusBridge(root=self.root / "terminus-bridge", tracer=self.tracer)
        self.max_depth = max_depth
        self.max_fanout = max_fanout
        # Shared, persistent evolution ledger: survives restarts and is the
        # source for the human-review Terminus control plane.
        self.registry = registry or EvolutionRegistry(
            self.root / "terminus-bridge" / "evolution-ledger.json")

    async def run(
        self,
        issue: dict[str, Any],
        depth: int = 0,
        chain: tuple[str, ...] = (),
        reviewer: Callable[[EvolutionCandidate], bool] | None = None,
    ) -> MetaRun:
        issue_id = _safe_slug(str(issue["id"]))
        if issue_id in chain:
            raise CycleDetected(f"cycle detected: {' -> '.join(chain + (issue_id,))}")
        if depth > self.max_depth:
            raise RecursionDepthExceeded(f"depth {depth} > {self.max_depth}")

        run_id = uuid.uuid4().hex[:10]
        new_chain = chain + (issue_id,)
        meta_run = MetaRun(
            run_id=run_id, issue_id=issue_id, depth=depth, chain=new_chain,
            status="aborted",
        )
        # Per-branch workspace tree: <root>/meta-runs/<issue>-<run>/...
        branch_root = self.root / "meta-runs" / f"{issue_id}-{run_id}"
        factory = SoftwareFactory(
            root=branch_root,
            backend=self.backend,
            tracer=self.tracer,
            metrics=self.metrics,
        )
        gate = ProtocolEvolutionGate(meta=factory.meta, tracer=self.tracer,
                                     metrics=self.metrics, registry=self.registry)

        # Knowledge-centric seeding: read distilled lessons before the run.
        seeds = self.knowledge.search(f"{issue_id} {issue.get('desc', '')}", top_k=3)
        for entry in seeds:
            factory.meta.evolve({
                "success": True,
                "source": entry.source,
                "observation": entry.text,
                "contract_role": None,
            })
        meta_run.notes.append(f"seeded {len(seeds)} knowledge entries")

        try:
            report: JobReport = await factory.run_job(issue)
            meta_run.job_report = report.to_dict()
            meta_run.workspace = report.workspace
            meta_run.protocol_hash = report.protocol_hash
            meta_run.cost_usd = _job_cost(report)

            # Propose an evolution candidate from this run (stays pending unless
            # a reviewer is supplied: no silent self-modification).
            candidate = gate.propose(label=f"{issue_id}:v{gate.meta.version}")

            subtasks = list(issue.get("subtasks", []))
            if depth < self.max_depth and subtasks:
                spawned: list[MetaRun] = []
                for sub in subtasks[: self.max_fanout]:
                    sub_issue = {"id": str(sub["id"]), "desc": sub.get("desc", ""),
                                 **{k: v for k, v in sub.items() if k not in ("id", "desc")}}
                    try:
                        child = await self._spawn_child(sub_issue, depth + 1, new_chain,
                                                        reviewer, parent_base=branch_root / "spawn")
                    except (MetaFactoryError, UnsafeJobError) as exc:
                        child = MetaRun(run_id=uuid.uuid4().hex[:10],
                                        issue_id=str(sub.get("id", "?")), depth=depth + 1,
                                        chain=new_chain, status="error", error=str(exc))
                    spawned.append(child)
                meta_run.children = spawned
            elif subtasks:
                meta_run.notes.append(
                    f"depth_capped: {len(subtasks)} subtasks not spawned (max_depth={self.max_depth})")

            # Knowledge-centric accumulation: distill child outcomes.
            for child in meta_run.children:
                self.knowledge.record(
                    source=f"meta-factory:{child.issue_id}",
                    text=f"sub-factory {child.issue_id} at depth {child.depth} "
                         f"-> {child.status} (protocol {child.protocol_hash})",
                    domain=issue_id, tags=("recursive", "factory"), origin="factory",
                )
                factory.meta.evolve({
                    "success": child.status in ("merged", "depth_capped"),
                    "source": child.issue_id,
                    "observation": f"child {child.issue_id} -> {child.status}",
                    "contract_role": None,
                })
                meta_run.knowledge_recorded += 1

            # Review gate: explicit decision or deliberate pending.
            if reviewer is not None:
                gate.auto_review(reviewer, reviewer="review-policy")
            meta_run.evolution = gate.history()

            final = factory.meta.distill()
            meta_run.protocol_hash = final.hash
            self.bridge.publish(workspace_id=f"{issue_id}@{run_id}", meta=factory.meta)

            if report.status == "merged":
                child_statuses = {c.status for c in meta_run.children}
                if child_statuses and not child_statuses <= {"merged", "depth_capped"}:
                    meta_run.status = "partial"
                else:
                    meta_run.status = "merged"
            else:
                meta_run.status = report.status
        except Exception as exc:  # noqa: BLE001 - record, never crash the parent
            meta_run.status = "aborted"
            meta_run.error = str(exc)
            self.tracer.emit("meta_factory.error", issue=issue_id, depth=depth,
                             error=str(exc))

        self.tracer.emit("meta_factory.run.end", run_id=run_id, issue=issue_id,
                         depth=depth, status=meta_run.status,
                         children=len(meta_run.children),
                         protocol_hash=meta_run.protocol_hash)
        self.metrics.inc(f"meta_factory.runs.{meta_run.status}")
        return meta_run

    async def _spawn_child(self, issue: dict[str, Any], depth: int,
                           chain: tuple[str, ...],
                           reviewer: Callable[[EvolutionCandidate], bool] | None,
                           parent_base: Path) -> MetaRun:
        child = MetaFactory(
            root=parent_base,
            backend=self.backend,
            knowledge=self.knowledge,
            bridge=self.bridge,
            metrics=self.metrics,
            tracer=self.tracer,
            max_depth=self.max_depth,
            max_fanout=self.max_fanout,
            registry=self.registry,
        )
        return await child.run(issue, depth=depth, chain=chain, reviewer=reviewer)


def _job_cost(report: JobReport) -> float:
    return sum(float(v.get("cost_usd", 0.0)) for v in report.budget.values())
