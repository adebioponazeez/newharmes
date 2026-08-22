"""Production hardening: durable store, hard deadlines, auth, deployment."""
from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path

from _util import raises, workspace
from engine.jobstore import JobStore
from engine.policy import Policy, default_policy
from factories.codegen.software_factory import (
    DryRunBackend,
    JobDeadlineError,
    SoftwareFactory,
)


def _run(coro):
    return asyncio.run(coro)


def _policy_with(job_wall_ms: int, enforce_latency: bool = True) -> Policy:
    raw = default_policy().raw
    raw = dict(raw)
    raw["job_wall_ms"] = job_wall_ms
    raw["enforce_latency"] = enforce_latency
    return Policy.from_dict(raw)


# -- durable job store -------------------------------------------------------
def test_jobstore_roundtrip_and_persistence():
    with workspace(Path(".")) as tmp:
        store = JobStore(tmp / "jobs.db")
        assert store.begin("j1", "issue-1", "trace-1") == "created"
        store.record_task("j1", "coder", "ok", 1200, 0.03, 40)
        store.finish("j1", "merged", {"job_id": "j1", "status": "merged"})
        row = store.get("j1")
        assert row["status"] == "merged"
        assert row["payload"]["status"] == "merged"
        assert store.tasks("j1")[0]["role"] == "coder"
        assert any(e["kind"] == "job.merged" for e in store.events("j1"))
        # reopen -> persists (WAL)
        store2 = JobStore(tmp / "jobs.db")
        assert store2.get("j1")["status"] == "merged"
        assert store2.stats()["jobs"] == 1


def test_crash_recovery_from_stale_running_job():
    with workspace(Path(".")) as tmp:
        store = JobStore(tmp / "jobs.db", stale_seconds=0.0)
        store.begin("j1", "issue-1", "trace-1", status="running")
        # simulate crash: row is running and heartbeat is stale
        # -> next worker re-enters and recovers as orphaned
        assert store.begin("j1", "issue-1", "trace-2") == "resumed"
        assert store.get("j1")["status"] == "orphaned"


def test_factory_with_store_persists_every_phase():
    with workspace(Path(".")) as tmp:
        store = JobStore(tmp / "jobs.db")
        factory = SoftwareFactory(root=tmp / "ws", backend=DryRunBackend(), store=store)
        report = _run(factory.run_job({"id": "durable", "desc": "x"}))
        assert report.status == "merged"
        row = store.get(report.job_id)
        assert row["status"] == "merged"
        assert row["protocol_hash"] == report.protocol_hash
        assert {t["role"] for t in store.tasks(report.job_id)} == {
            "architect", "coder", "tester", "security"}
        kinds = {e["kind"] for e in store.events(report.job_id)}
        assert "job.created" in kinds and "job.merged" in kinds


def test_factory_recovery_returns_saved_report_without_rerun():
    with workspace(Path(".")) as tmp:
        store = JobStore(tmp / "jobs.db")
        factory = SoftwareFactory(root=tmp / "ws", backend=DryRunBackend(), store=store)
        first = _run(factory.run_job({"id": "rec", "desc": "x"}))
        second = SoftwareFactory(root=tmp / "ws", backend=DryRunBackend(), store=store)
        recovered = _run(second.run_job({"id": "rec", "desc": "x"}, job_id=first.job_id))
        assert recovered.status == "merged"
        assert recovered.job_id == first.job_id
        assert recovered.protocol_hash == first.protocol_hash
        # no second job.start emitted for the recovered job
        assert len([e for e in second.tracer.events if e["event"] == "factory.job.start"]) == 0
        assert len([e for e in second.tracer.events if e["event"] == "factory.job.recovered"]) == 1


# -- hard deadlines ----------------------------------------------------------
class SlowBackend(DryRunBackend):
    def __init__(self, sleep: float = 0.3):
        super().__init__()
        self.sleep = sleep

    async def execute(self, role, plan, workspace):
        if role == "coder":
            await asyncio.sleep(self.sleep)
        return await super().execute(role, plan, workspace)


def test_job_deadline_aborts_runaway_job():
    with workspace(Path(".")) as tmp:
        from engine.kernel import KernelEngine
        policy = _policy_with(job_wall_ms=150, enforce_latency=False)
        factory = SoftwareFactory(root=tmp, backend=SlowBackend(0.3),
                                  kernel=KernelEngine(policy=policy))
        report = _run(factory.run_job({"id": "slow", "desc": "x"}))
        assert report.status == "aborted"
        assert "deadline exceeded" in report.error
        # deadline is reported as an event
        assert any(ev["event"] == "factory.job.deadline" for ev in factory.tracer.events)


def test_latency_class_hard_cancellation():
    with workspace(Path(".")) as tmp:
        from engine.kernel import KernelEngine, KernelError
        policy = _policy_with(job_wall_ms=5000, enforce_latency=True)
        kernel = KernelEngine(policy=policy)
        token = kernel.register("a1", "coder")

        async def work():
            await asyncio.sleep(0.3)  # HRT max = 100ms -> must be cancelled
            return 10, 0.01, {"ok": True}

        with raises(KernelError, match="latency class HRT exceeded"):
            _run(kernel.schedule_async("a1", token, "HRT", work))
        snap = kernel.metrics.snapshot()
        assert snap["counter:kernel.latency.cancelled{latency_class=HRT}"] == 1


def test_enforce_latency_false_allows_slow_work():
    with workspace(Path(".")) as tmp:
        from engine.kernel import KernelEngine
        policy = _policy_with(job_wall_ms=5000, enforce_latency=False)
        kernel = KernelEngine(policy=policy)
        token = kernel.register("a1", "coder")

        async def work():
            await asyncio.sleep(0.3)
            return 10, 0.01, {"ok": True}

        result, _ = _run(kernel.schedule_async("a1", token, "HRT", work))
        assert result == {"ok": True}


# -- control plane security --------------------------------------------------
def test_control_auth_rate_health_metrics():
    import json
    from factories.meta_factory.terminus_http import TerminusControl
    from protocols.meta.registry import EvolutionRegistry

    with workspace(Path(".")) as tmp:
        reg = EvolutionRegistry(tmp / "ledger.json")
        control = TerminusControl(registry=reg, auth_token="s3cret-token-1234567890",
                                  rate_limit_per_min=3)
        headers_ok = {"Authorization": "Bearer s3cret-token-1234567890"}
        headers_bad = {"Authorization": "Bearer wrong"}
        # healthz/metrics open + work
        status, _, body = control.handle("GET", "/healthz", {}, b"")
        assert status == 200 and json.loads(body)["status"] == "ok"
        status, _, body = control.handle("GET", "/metrics", {}, b"")
        assert status == 200 and b"ag_counters_total" in body
        # /api/state requires a valid token
        assert control.handle("GET", "/api/state", {}, b"", headers_bad)[0] == 401
        status, _, body = control.handle("GET", "/api/state", {}, b"", headers_ok)
        assert status == 200
        # rate limit (3/min) trips on the 4th request from the same ip
        codes = []
        for _ in range(4):
            codes.append(control.handle("GET", "/api/state", {}, b"", headers_ok,
                                        client_ip="10.0.0.1")[0])
        assert codes[3] == 429
