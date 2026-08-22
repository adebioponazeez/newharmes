"""L5/L6 Software Factory: issue -> workspace -> agents -> verify -> merge.

Grounded on Meta DevMate's source-control-native agent loop (agents operate at
the repo/issue layer, not inside editors), LangGraph-style stateful pipelines,
CrewAI role-based crews, MetaGPT's SOP roles, and the "reviewer separate from
implementer" pattern.  Pluggable by design: FactoryBackend is the only
extension point, so DryRunBackend (deterministic, offline) can be swapped for
a live MCP/A2A, LangGraph or Claude/Codex backend with zero orchestration
changes.

Safety invariants enforced regardless of backend:
  * every agent runs through the kernel gate (default-deny + short-lived tokens),
  * workspace writes are confined to the job workspace (path traversal rejected),
  * budgets are hard caps (breach => abort, never partial spend),
  * verification is an independent role (verifier != implementers),
  * jobs are idempotent by job_id,
  * every job is pinned to a meta-protocol hash (audit/replay).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from engine.kernel import CapabilityToken, KernelEngine, KernelError
from engine.policy import default_policy
from observability.metrics import Metrics
from observability.traces import Tracer
from protocols.meta.meta_protocol import MetaProtocol
from protocols.verification.contracts import BehavioralContract, check_contract

ROLES = ["manager", "architect", "coder", "tester", "security", "verifier"]
IMPLEMENTER_ROLES = ["architect", "coder", "tester", "security"]
LATENCY_CLASS = "SRT"  # software-factory pipeline work is soft-real-time

# Contracts pin the *structural* invariants per role.  Quality (tests pass,
# audit clean) is the independent verifier's jurisdiction, not the contract's:
# that separation is what makes "reviewer distinct from implementer" real.
META_CONTRACTS: dict[str, BehavioralContract] = {
    "manager": BehavioralContract(
        role="manager",
        preconditions=({"op": "ne", "path": "issue.id", "value": ""},),
        postconditions=(
            {"op": "true", "path": "plan.ready"},
            {"op": "contains", "path": "plan.steps", "value": "implement"},
        ),
        version="1.0",
        description="a plan with an implement step exists before dispatch",
    ),
    "architect": BehavioralContract(
        role="architect",
        preconditions=({"op": "true", "path": "plan.ready"},),
        postconditions=({"op": "eq", "path": "result.ok", "value": True},),
        version="1.0",
        description="design artifacts are well-formed",
    ),
    "coder": BehavioralContract(
        role="coder",
        preconditions=({"op": "true", "path": "plan.ready"},),
        postconditions=({"op": "eq", "path": "result.ok", "value": True},),
        version="1.0",
        description="coder returns a well-formed result object",
    ),
    "tester": BehavioralContract(
        role="tester",
        preconditions=({"op": "true", "path": "plan.ready"},),
        postconditions=({"op": "eq", "path": "result.ok", "value": True},),
        version="1.0",
        description="test run returns a verdict",
    ),
    "security": BehavioralContract(
        role="security",
        preconditions=({"op": "true", "path": "plan.ready"},),
        postconditions=({"op": "eq", "path": "result.ok", "value": True},),
        version="1.0",
        description="audit returns a verdict",
    ),
    "verifier": BehavioralContract(
        role="verifier",
        preconditions=({"op": "true", "path": "plan.ready"},),
        # Contract checks SHAPE (a verdict exists, by the independent reviewer).
        # Verdict CONTENT (pass/fail) is the verifier's authority, not a contract
        # violation -- a negative verdict must land as `verification_failed`.
        postconditions=(
            {"op": "contains", "path": "result", "value": "ok"},
            {"op": "eq", "path": "result.reviewer", "value": "verifier"},
        ),
        version="1.0",
        description="independent reviewer returns a shaped verdict before merge",
    ),
}


class FactoryError(RuntimeError):
    """Fatal, deterministic orchestration failure (no retry)."""


class TransientError(FactoryError):
    """Recoverable backend failure (network, rate limit) - retried with backoff."""


class UnsafeJobError(FactoryError):
    """Input rejected before any work happens (unsafe id, escaping path)."""


class JobDeadlineError(FactoryError):
    """Hard wall-clock deadline exceeded (job_wall_ms from policy)."""


@dataclass
class JobReport:
    job_id: str
    issue_id: str
    trace_id: str
    workspace: str
    status: str
    verification: dict[str, Any]
    merged: bool
    protocol_hash: str
    budget: dict[str, Any]
    artifacts_written: list[str] = field(default_factory=list)
    error: str = ""
    started_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "issue_id": self.issue_id,
            "trace_id": self.trace_id,
            "workspace": self.workspace,
            "status": self.status,
            "merged": self.merged,
            "protocol_hash": self.protocol_hash,
            "budget": self.budget,
            "artifacts_written": self.artifacts_written,
            "error": self.error,
            "verification": self.verification,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobReport":
        return cls(
            job_id=data["job_id"], issue_id=data["issue_id"],
            trace_id=data["trace_id"], workspace=data["workspace"],
            status=data["status"], verification=data.get("verification", {}),
            merged=bool(data.get("merged", False)),
            protocol_hash=data.get("protocol_hash", ""),
            budget=data.get("budget", {}),
            artifacts_written=list(data.get("artifacts_written", [])),
            error=data.get("error", ""),
        )


class FactoryBackend(ABC):
    """The ONLY plug-and-play extension point (backend seam)."""

    @abstractmethod
    async def plan(self, issue: dict[str, Any]) -> dict[str, Any]: ...
    @abstractmethod
    async def execute(self, role: str, plan: dict[str, Any], workspace: Path) -> dict[str, Any]: ...
    @abstractmethod
    async def verify(self, plan: dict[str, Any], results: dict[str, dict[str, Any]],
                     workspace: Path) -> dict[str, Any]: ...


class DryRunBackend(FactoryBackend):
    """Deterministic offline backend: exercises the orchestration, not the model."""

    def __init__(self, *, coder_tests_passed: bool = True, audit_ok: bool = True,
                 coder_failures_before_success: int = 0,
                 run_seconds: float = 0.0) -> None:
        self.coder_tests_passed = coder_tests_passed
        self.audit_ok = audit_ok
        self._coder_failures_left = coder_failures_before_success
        self.run_seconds = run_seconds

    async def plan(self, issue: dict[str, Any]) -> dict[str, Any]:
        return {
            "ready": True,
            "summary": f"implement {issue['id']}: {issue.get('desc', '')}",
            "steps": ["design", "implement", "test", "audit"],
            "target": f"src/{issue['id']}.py",
        }

    async def execute(self, role: str, plan: dict[str, Any], workspace: Path) -> dict[str, Any]:
        if self.run_seconds:
            await asyncio.sleep(self.run_seconds)
        if role == "architect":
            return {"ok": True, "tokens": 800, "cost_usd": 0.02, "tests_passed": True,
                    "artifacts": {"design.md": f"# Design\n{plan['summary']}\n"}}
        if role == "coder":
            if self._coder_failures_left > 0:
                self._coder_failures_left -= 1
                raise TransientError("injected transient backend failure")
            return {"ok": True, "tokens": 1200, "cost_usd": 0.03,
                    "tests_passed": self.coder_tests_passed,
                    "artifacts": {plan["target"]: _solution_template(plan, role)}}
        if role == "tester":
            return {"ok": True, "tokens": 600, "cost_usd": 0.01, "tests_passed": True,
                    "ran": True, "artifacts": {f"tests/test_{plan['target'].split('/')[-1]}":
                                               f"def test_target():\n    assert True  # {plan['summary']}"}}
        if role == "security":
            return {"ok": True, "tokens": 400, "cost_usd": 0.01, "audit_ok": self.audit_ok,
                    "artifacts": {"SECURITY.md": "# Security review\napproved\n" if self.audit_ok
                                  else "# Security review\nfindings pending\n"}}
        raise FactoryError(f"unknown role: {role}")

    async def verify(self, plan: dict[str, Any], results: dict[str, dict[str, Any]],
                     workspace: Path) -> dict[str, Any]:
        checks = {
            "plan_ok": bool(plan.get("ready")),
            "coder_ok": bool(results.get("coder", {}).get("ok")),
            "tests_passed": bool(results.get("coder", {}).get("tests_passed")),
            "tester_ran": bool(results.get("tester", {}).get("ran")),
            "security_ok": bool(results.get("security", {}).get("audit_ok")),
            "artifacts_present": bool(results.get("coder", {}).get("artifacts")),
        }
        ok = all(checks.values())
        return {
            "ok": ok,
            "reviewer": "verifier",
            "checks": checks,
            "reason": "all checks passed" if ok else "one or more independent checks failed",
        }


def _solution_template(plan: dict[str, Any], role: str) -> str:
    return (
        f'"""Generated by {role} for {plan["summary"]}"""\n\n'
        "def target() -> int:\n    return 42\n"
    )


def _safe_slug(issue_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", issue_id):
        raise UnsafeJobError(f"unsafe issue id: {issue_id!r}")
    return issue_id


class SoftwareFactory:
    def __init__(
        self,
        root: str | Path = "workspaces",
        backend: FactoryBackend | None = None,
        kernel: KernelEngine | None = None,
        tracer: Tracer | None = None,
        metrics: Metrics | None = None,
        meta: MetaProtocol | None = None,
        judge: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        store: Any = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.store = store  # durable JobStore (None = legacy in-memory mode)
        self.backend = backend or DryRunBackend()
        self.kernel = kernel or KernelEngine(policy=default_policy(), tracer=tracer, metrics=metrics)
        self.policy = self.kernel.policy
        self.tracer = tracer or self.kernel.tracer
        self.metrics = metrics or self.kernel.metrics
        self.meta = meta or MetaProtocol()
        self.judge = judge  # optional external/consensus judge (independent layer)
        for role, contract in META_CONTRACTS.items():
            self.meta.register_contract(role, contract)
        self._jobs: dict[str, JobReport] = {}

    # -- public API ----------------------------------------------------------
    async def run_job(self, issue: dict[str, Any], job_id: str | None = None) -> JobReport:
        issue_id = _safe_slug(str(issue["id"]))
        job_id = job_id or hashlib.sha256(
            f"{issue_id}|{issue.get('desc', '')}".encode("utf-8")).hexdigest()[:12]
        if job_id in self._jobs:
            self.tracer.emit("factory.job.idempotent_hit", job_id=job_id, issue=issue_id)
            return self._jobs[job_id]

        # Durable recovery: a completed job from a previous process is returned
        # from the store instead of re-executed (event-sourced idempotency).
        if self.store is not None:
            saved = self.store.get(job_id)
            if saved is not None and saved["status"] in (
                    "merged", "verification_failed", "aborted") and saved["payload"]:
                report = JobReport.from_dict(saved["payload"])
                self._jobs[job_id] = report
                self.tracer.emit("factory.job.recovered", job_id=job_id,
                                 status=report.status)
                return report

        trace_id = self.tracer.new_trace_id()
        self.metrics.inc("factory.jobs.started")
        self.tracer.emit("factory.job.start", trace_id=trace_id, job_id=job_id, issue=issue_id)
        if self.store is not None:
            try:
                self.store.begin(job_id, issue_id, trace_id)
                self.store.touch(job_id)
            except Exception as exc:  # noqa: BLE001 - store failure must not kill jobs
                self.tracer.emit("factory.store.error", job_id=job_id,
                                 reason=f"{type(exc).__name__}: {exc}")

        workspace = self._make_workspace(issue_id, job_id)
        plan: dict[str, Any] = {}
        results: dict[str, dict[str, Any]] = {}
        verification: dict[str, Any] = {}
        token_of: dict[str, CapabilityToken] = {}
        status, abort_reason, written = "merged", "", []

        async def pipeline() -> dict[str, Any]:
            nonlocal plan, results, verification, written
            for role in ROLES:
                token_of[role] = self.kernel.register(f"{job_id}:{role}", role)

            plan = await self._call_with_retry(
                self.backend.plan, issue, job_id=job_id, trace_id=trace_id, label="plan")
            self._contract_gate("manager", {"issue": issue, "plan": plan})
            self._store_event(job_id, "plan", {"status": "ok"})

            for role in IMPLEMENTER_ROLES:
                results[role] = await self._call_with_retry(
                    lambda r=role: self._run_specialist(r, plan, workspace, token_of[r],
                                                        job_id, trace_id),
                    job_id=job_id, trace_id=trace_id, label=f"specialist:{role}")
                self._contract_gate(role, {"plan": plan, "result": results[role]})
                self._store_task(job_id, role, results[role])

            verification = await self._call_with_retry(
                self.backend.verify, plan, results, workspace,
                job_id=job_id, trace_id=trace_id, label="verify")
            self._contract_gate("verifier", {"plan": plan, "result": verification})

            # Independent external/consensus judge (optional layer on top of the
            # verifier role): its verdict ANDs with the backend verdict.
            judge_block: dict[str, Any] = {}
            if self.judge is not None:
                judge_block = self.judge({
                    "plan": plan, "results": results,
                    "verification": verification,
                    "issue": issue, "job_id": job_id,
                })
                verification = {**verification, "judge": judge_block}
                self.tracer.emit("factory.judge.verdict", trace_id=trace_id,
                                 job_id=job_id,
                                 approved=bool(judge_block.get("approved", True)),
                                 reason=judge_block.get("reason", ""))
                self.metrics.inc(
                    "factory.judge.approved" if bool(judge_block.get("approved", True))
                    else "factory.judge.rejected")

            written = self._write_artifacts(workspace, results, job_id, trace_id)
            ok = bool(verification.get("ok")) and all(r.get("ok") for r in results.values())
            if self.judge is not None:
                ok = ok and bool(judge_block.get("approved", True))
            return {"ok": ok, "written": written}

        try:
            # HARD job wall-clock deadline from policy (cancels a runaway job).
            outcome = await asyncio.wait_for(
                pipeline(), timeout=self.policy.job_wall_ms / 1000.0)
            ok = bool(outcome["ok"])
            written = outcome["written"]
            if ok:
                status = "merged"
                self.metrics.inc("factory.jobs.merged")
            else:
                status = "verification_failed"
                self.metrics.inc("factory.jobs.verification_failed")
        except asyncio.TimeoutError:
            status, ok, abort_reason = "aborted", False, \
                f"job deadline exceeded ({self.policy.job_wall_ms}ms)"
            written = []
            self.metrics.inc("factory.jobs.aborted")
            self.tracer.emit("factory.job.abort", trace_id=trace_id, job_id=job_id,
                             reason=abort_reason)
            self.tracer.emit("factory.job.deadline", trace_id=trace_id,
                             job_id=job_id, wall_ms=self.policy.job_wall_ms)
        except (KernelError, FactoryError, ValueError) as exc:
            status, ok, abort_reason = "aborted", False, str(exc)
            written = []
            self.metrics.inc("factory.jobs.aborted")
            self.tracer.emit("factory.job.abort", trace_id=trace_id, job_id=job_id,
                             reason=abort_reason)

        blueprint = self.meta.distill()
        report = JobReport(
            job_id=job_id,
            issue_id=issue_id,
            trace_id=trace_id,
            workspace=str(workspace),
            status=status,
            verification={
                "ok": ok,
                "checks": verification.get("checks", {}),
                "reason": verification.get("reason", abort_reason),
                "judge": verification.get("judge", {}),
            },
            merged=ok and status == "merged",
            protocol_hash=blueprint.hash,
            budget=self._budget_snapshot(job_id),
            artifacts_written=written,
            error=abort_reason,
        )
        (workspace / "job-report.json").write_text(
            json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        self._jobs[job_id] = report
        duration_ms = round((time.time() - report.started_at) * 1000, 2)
        self.metrics.observe("factory.job.duration_ms", duration_ms,
                             labels={"status": status})
        if self.store is not None:
            try:
                self.store.finish(job_id, status, report.to_dict())
            except Exception as exc:  # noqa: BLE001 - never fail a job on store write
                self.tracer.emit("factory.store.error", job_id=job_id,
                                 reason=f"{type(exc).__name__}: {exc}")
        self.tracer.emit("factory.job.end", trace_id=trace_id, job_id=job_id,
                         status=status, merged=report.merged, protocol_hash=blueprint.hash)
        return report

    def get_job(self, job_id: str) -> JobReport | None:
        return self._jobs.get(job_id)

    # -- internals -----------------------------------------------------------
    def _make_workspace(self, issue_id: str, job_id: str) -> Path:
        base = self.root / "project-specific" / f"{issue_id}-{job_id}"
        base.mkdir(parents=True, exist_ok=True)
        return base.resolve()

    async def _run_specialist(self, role: str, plan: dict[str, Any], workspace: Path,
                              token: CapabilityToken, job_id: str, trace_id: str) -> dict[str, Any]:
        self.tracer.emit("factory.specialist.start", trace_id=trace_id, job_id=job_id, role=role)

        async def work() -> tuple[int, float, dict[str, Any]]:
            res = await self.backend.execute(role, plan, workspace)
            return int(res.get("tokens", 0)), float(res.get("cost_usd", 0.0)), res

        result, _tracker = await self.kernel.schedule_async(
            token.agent_id, token, LATENCY_CLASS, work)
        self.tracer.emit("factory.specialist.end", trace_id=trace_id, job_id=job_id,
                         role=role, ok=result.get("ok"))
        return result

    def _contract_gate(self, role: str, state: dict[str, Any]) -> None:
        contract = self.meta.contracts.get(role)
        if contract is None:
            raise FactoryError(f"no behavioral contract registered for role {role}")
        report = check_contract(contract, state, state)
        self.tracer.emit("protocol.contract.check", role=role, ok=report.ok,
                         unmet_pre=report.unmet_pre, unmet_post=report.unmet_post)
        if not report.ok:
            raise FactoryError(f"contract violated for {role}: {report.to_dict()}")

    def _write_artifacts(self, workspace: Path, results: dict[str, dict[str, Any]],
                         job_id: str, trace_id: str) -> list[str]:
        written: list[str] = []
        for role, result in results.items():
            for rel, content in result.get("artifacts", {}).items():
                target = (workspace / rel).resolve()
                if not target.is_relative_to(workspace):
                    self.tracer.emit("factory.write.blocked", trace_id=trace_id,
                                     job_id=job_id, role=role, path=rel,
                                     reason="path escapes workspace")
                    raise FactoryError(f"artifact escapes workspace: {rel}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                written.append(rel)
                self.tracer.emit("factory.write", trace_id=trace_id, job_id=job_id,
                                 role=role, path=rel)
        return written

    def _budget_snapshot(self, job_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for role in ROLES:
            tracker = self.kernel._budgets.get(f"{job_id}:{role}")
            out[role] = {
                "tokens_used": tracker.tokens_used if tracker else 0,
                "cost_usd": round(tracker.cost_usd, 4) if tracker else 0.0,
                "wall_ms": tracker.wall_ms if tracker else 0,
                "breached": tracker.breached if tracker else False,
            }
        return out

    def _store_task(self, job_id: str, role: str, result: dict[str, Any]) -> None:
        if self.store is None:
            return
        try:
            self.store.record_task(job_id, role,
                                   "ok" if result.get("ok") else "failed",
                                   int(result.get("tokens", 0)),
                                   float(result.get("cost_usd", 0.0)),
                                   int(result.get("wall_ms", 0)),
                                   str(result.get("error", "")))
        except Exception as exc:  # noqa: BLE001
            self.tracer.emit("factory.store.error", job_id=job_id,
                             reason=f"{type(exc).__name__}: {exc}")

    def _store_event(self, job_id: str, kind: str, data: dict[str, Any]) -> None:
        if self.store is None:
            return
        try:
            self.store.event(job_id, kind, data)
        except Exception as exc:  # noqa: BLE001
            self.tracer.emit("factory.store.error", job_id=job_id,
                             reason=f"{type(exc).__name__}: {exc}")

    async def _call_with_retry(self, fn: Any, *args: Any, job_id: str,
                               trace_id: str, label: str) -> Any:
        backoff = self.policy.retry_backoff_ms
        last_err: Exception | None = None
        for attempt in range(self.policy.max_retries + 1):
            try:
                return await fn(*args)
            except TransientError as exc:
                last_err = exc
                if attempt >= self.policy.max_retries:
                    break
                delay = backoff[min(attempt, len(backoff) - 1)] / 1000.0
                self.tracer.emit("factory.retry", trace_id=trace_id, job_id=job_id,
                                 label=label, attempt=attempt, delay_s=delay, reason=str(exc))
                await asyncio.sleep(delay)
            except (KernelError, FactoryError, ValueError):
                # Fatal: budget breach, contract violation, unsafe input.
                raise
        assert last_err is not None
        raise FactoryError(f"{label} failed after {self.policy.max_retries} retries: {last_err}")
