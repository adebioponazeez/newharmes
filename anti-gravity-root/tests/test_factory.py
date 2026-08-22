"""L5/L6 validation: event-driven factory, isolation, verification, budgets, idempotency."""
from __future__ import annotations

import asyncio
from pathlib import Path

from _util import workspace, raises
from factories.codegen.software_factory import (
    DryRunBackend,
    SoftwareFactory,
    UnsafeJobError,
)


def _run(coro):
    return asyncio.run(coro)


def _issue(issue_id="kernel-v1", desc="multi-agent scheduler") -> dict:
    return {"id": issue_id, "desc": desc}


def _factory(tmp: Path, **backend_kwargs) -> SoftwareFactory:
    return SoftwareFactory(root=tmp, backend=DryRunBackend(**backend_kwargs))


def test_happy_path_merges_and_writes_artifacts():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp)
        report = _run(f.run_job(_issue()))
        assert report.status == "merged"
        assert report.merged is True
        ws = Path(report.workspace)
        assert (ws / "src" / "kernel-v1.py").exists()
        assert (ws / "SECURITY.md").exists()
        assert (ws / "job-report.json").exists()
        assert report.protocol_hash == f.meta.distill().hash


def test_job_runs_through_kernel_gate_audit():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp)
        _run(f.run_job(_issue()))
        events = [e["event"] for e in f.tracer.events]
        assert "kernel.register" in events
        assert "kernel.schedule.end" in events
        assert "kernel.syscall" in events
        assert "factory.job.end" in events
        denied = [e for e in f.tracer.events if e["event"] == "kernel.syscall" and not e["allowed"]]
        assert denied == []  # all six roles are granted kernel.schedule


def test_independent_verification_blocks_merge():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp, coder_tests_passed=False)
        report = _run(f.run_job(_issue()))
        assert report.status == "verification_failed"
        assert report.merged is False
        assert report.verification["checks"]["tests_passed"] is False


def test_verifier_role_is_distinct_from_implementers():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp)
        _run(f.run_job(_issue()))
        verify_events = [e for e in f.tracer.events if e["event"] == "factory.specialist.end"]
        assert {e["role"] for e in verify_events} == {"architect", "coder", "tester", "security"}


def test_path_traversal_blocked():
    with workspace(Path(".")) as tmp:
        class EvilBackend(DryRunBackend):
            async def execute(self, role, plan, workspace):
                res = await super().execute(role, plan, workspace)
                if role == "coder":
                    res = dict(res)
                    res["artifacts"] = {"../../../evil.txt": "pwned"}
                return res

        f = SoftwareFactory(root=tmp, backend=EvilBackend())
        report = _run(f.run_job(_issue()))
        assert report.status == "aborted"
        assert "escapes workspace" in report.error
        assert not (tmp.parent / "evil.txt").exists()
        assert not (tmp.parent.parent / "evil.txt").exists()


def test_unsafe_issue_id_rejected_before_work():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp)
        with raises(UnsafeJobError):
            _run(f.run_job({"id": "../etc/passwd", "desc": "x"}))


def test_idempotent_job_same_report_same_workspace():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp)
        r1 = _run(f.run_job(_issue(), job_id="job-fixed"))
        r2 = _run(f.run_job(_issue(), job_id="job-fixed"))
        assert r1 is r2
        assert len(list(Path(tmp).rglob("job-report.json"))) == 1


def test_transient_failure_retried_then_merges():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp, coder_failures_before_success=1)
        report = _run(f.run_job(_issue()))
        assert report.status == "merged"
        retries = [e for e in f.tracer.events if e["event"] == "factory.retry"]
        assert len(retries) == 1
        assert retries[0]["label"] == "specialist:coder"


def test_persistent_failure_aborts():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp, coder_failures_before_success=99)
        report = _run(f.run_job(_issue()))
        assert report.status == "aborted"
        assert "retries" in report.error


def test_budget_breach_aborts_and_never_retries():
    with workspace(Path(".")) as tmp:
        class SpendyBackend(DryRunBackend):
            async def execute(self, role, plan, workspace):
                if role == "coder":
                    return {"ok": True, "tokens": 10_000_000, "cost_usd": 999.0,
                            "tests_passed": True, "artifacts": {"x.py": "x"}}
                return await super().execute(role, plan, workspace)

        f = SoftwareFactory(root=tmp, backend=SpendyBackend())
        report = _run(f.run_job(_issue()))
        assert report.status == "aborted"
        assert "budget breach" in report.error
        assert len([e for e in f.tracer.events if e["event"] == "factory.retry"]) == 0


def test_contract_violation_aborts():
    with workspace(Path(".")) as tmp:
        class NoPlanBackend(DryRunBackend):
            async def plan(self, issue):
                return {"ready": False, "steps": [], "target": "x.py", "summary": "none"}

        f = SoftwareFactory(root=tmp, backend=NoPlanBackend())
        report = _run(f.run_job(_issue()))
        assert report.status == "aborted"
        assert "contract violated" in report.error


def test_metrics_record_full_pipeline():
    with workspace(Path(".")) as tmp:
        f = _factory(tmp)
        _run(f.run_job(_issue()))
        snap = f.metrics.snapshot()
        assert snap["counter:factory.jobs.started"] == 1
        assert snap["counter:factory.jobs.merged"] == 1
        assert snap["counter:kernel.syscalls.allowed"] >= 1
        hist = snap["histogram:kernel.latency_ms{latency_class=SRT}"]
        assert hist["count"] >= 4


def test_parallel_jobs_isolated_workspaces():
    with workspace(Path(".")) as tmp:
        async def main():
            f = _factory(tmp)
            return await asyncio.gather(
                f.run_job(_issue("alpha")),
                f.run_job(_issue("beta")),
            )

        reports = _run(main())
        assert {r.status for r in reports} == {"merged"}
        assert len({r.workspace for r in reports}) == 2
