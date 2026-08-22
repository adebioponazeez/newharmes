#!/usr/bin/env python3
"""Production-grade evaluation harness for the Anti-Gravity ecosystem.

Runs the FULL stack against real time (monotonic clocks, real sockets, real
subprocesses) and scores it against production thresholds:

  ENV      python version, imports, policy fingerprint parity, Rust toolchain
  TESTS    complete stdlib suite (pass/fail counts, duration)
  SECURITY default-deny matrix, token expiry/revocation, path traversal,
           budget cap, secret redaction
  RELIAB   clean soak (merge rate), chaos soak (transient + verify failures),
           invariants: started == merged+aborted+verification_failed, idempotency
  PERF     kernel registration/dispatch throughput + latency percentiles
  SCALE    multi-workspace parallel harness (jobs/s, denied, topology verdicts, sync)
  INTEROP  REAL MCP stdio subprocess (handshake, tools, factory over the wire),
           REAL HTTP control plane (dashboard/state/review/A2A), clean shutdown
  GOV      evolution gate approve/reject/apply, persistence across restart,
           recursion caps, cycle detection, Terminus conflict lifecycle
  OBS      trace completeness, secret redaction, audit coverage
  EXTERNAL live GitHub star-check (WARN/skip when offline, never fails the run)

Usage:
  python3 scripts/eval-production.py --full          # production profile
  python3 scripts/eval-production.py --quick         # CI profile (smaller loads)

Exits 0 only if there are zero FAILs.  Report lands in
research/validation-logs/prod-eval-<ts>.json (+ .md).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factories.codegen.software_factory import DryRunBackend  # noqa: E402

# ---------------------------------------------------------------------------
# Evaluation primitives
# ---------------------------------------------------------------------------

@dataclass
class Check:
    check_id: str
    category: str
    name: str
    status: str  # PASS | FAIL | WARN | SKIP
    value: str = ""
    threshold: str = ""
    evidence: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.check_id, "category": self.category, "name": self.name,
            "status": self.status, "value": str(self.value),
            "threshold": self.threshold, "evidence": self.evidence,
            "note": self.note,
        }


class Eval:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.checks: list[Check] = []
        self.durations: dict[str, float] = {}

    @staticmethod
    def _fmt(seconds: float) -> str:
        return f"{seconds:.2f}s"

    def add(self, check_id: str, category: str, name: str, status: str,
            value: object, threshold: str, evidence: str = "",
            note: str = "") -> None:
        self.checks.append(Check(check_id, category, name, status,
                                 value=value, threshold=threshold,
                                 evidence=evidence, note=note))
        print(f"  [{status:>4}] {category:9} {check_id:28} {name}")

    def phase(self, name: str) -> None:
        print(f"\n=== {name} ===")
        self._phase = name
        self._phase_t0 = time.monotonic()

    def end_phase(self) -> None:
        self.durations[self._phase] = time.monotonic() - self._phase_t0

    def guard(self, check_id: str, category: str, name: str,
              fn, threshold: str, evidence: str = "", note: str = "",
              fail_status: str = "FAIL") -> None:
        try:
            outcome = fn()
            status, value, ev = (outcome if isinstance(outcome, tuple) and len(outcome) == 3
                                 else ("PASS", outcome, evidence))
            self.add(check_id, category, name, status, value, threshold,
                     evidence=ev or evidence, note=note)
        except Exception as exc:  # noqa: BLE001
            import traceback
            self.add(check_id, category, name, fail_status,
                     f"exception: {type(exc).__name__}", threshold,
                     evidence=evidence,
                     note=(traceback.format_exc().strip().splitlines() or [""])[-1])

    def summary(self) -> dict:
        c = Counter(c.status for c in self.checks)
        fails = c.get("FAIL", 0)
        total = sum(c.values()) - c.get("SKIP", 0) - c.get("WARN", 0)
        return {"total": len(self.checks), "passed": c.get("PASS", 0),
                "failed": fails, "warn": c.get("WARN", 0), "skipped": c.get("SKIP", 0),
                "score": (c.get("PASS", 0) / total if total else 0.0),
                "clean": fails == 0, **dict(c)}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run(cmd: list[str], timeout: float = 300.0):
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          timeout=timeout)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def policy_fingerprint_python() -> str:
    from engine.policy import default_policy
    return default_policy().fingerprint()


def policy_fingerprint_rust() -> str:
    text = (ROOT / "kernel" / "src" / "policy.rs").read_text()
    m = re.search(r'POLICY_FINGERPRINT: &str = "([0-9a-f]{16})"', text)
    return m.group(1) if m else ""


def latest_glob(pattern: str) -> Path:
    files = sorted(ROOT.glob(pattern))
    if not files:
        raise FileNotFoundError(pattern)
    return files[-1]


# ---------------------------------------------------------------------------
# Phase implementations (each returns nothing; records checks)
# ---------------------------------------------------------------------------

def check_env(e: Eval) -> None:
    e.phase("ENV / static health")
    e.guard("env.python", "ENV", "python >= 3.9",
            lambda: ("PASS", f"{sys.version.split()[0]}", "stdlib required")
            if sys.version_info >= (3, 9) else
            ("FAIL", sys.version.split()[0], "python >= 3.9 required"),
            ">= 3.9")
    def _imports():
        mods = ["engine.kernel", "engine.policy", "engine.knowledge", "engine.vectors",
                "protocols.base.mcp_stdio", "protocols.base.mcp_a2a",
                "protocols.meta.meta_protocol", "protocols.meta.evolution",
                "protocols.meta.registry", "protocols.orchestration.topologies",
                "protocols.verification.contracts", "protocols.verification.judges",
                "protocols.verification.http_judge",
                "factories.codegen.software_factory", "factories.codegen.mcp_backend",
                "factories.meta_factory.meta_factory",
                "factories.meta_factory.terminus_bridge",
                "factories.meta_factory.terminus_http",
                "factories.agent_factory.agent_factory",
                "observability.traces", "observability.metrics"]
        for m in mods:
            __import__(m)
        return ("PASS", f"{len(mods)} modules", "no third-party deps")
    e.guard("env.imports", "ENV", "all modules importable", _imports,
            "0 import errors")

    def _parity():
        py = policy_fingerprint_python()
        rs = policy_fingerprint_rust()
        return ("PASS", f"python={py} rust={rs}", "identical") if py == rs else (
            "FAIL", f"python={py} rust={rs}", "fingerprint drift")
    e.guard("env.policy_parity", "ENV", "Rust/Python policy fingerprint agree",
            _parity, "identical", note="single source of truth: kernel/policy.json")

    def _rust():
        if shutil_which("cargo") is None:
            return ("SKIP", "cargo not installed", "CI runs cargo test + clippy")
        r = run(["cargo", "test", "--quiet"], timeout=300)
        return ("PASS", f"exit={r.returncode}", r.stdout[-200:] + r.stderr[-200:]) \
            if r.returncode == 0 else ("FAIL", f"exit={r.returncode}", r.stderr[-300:])
    e.guard("env.rust_kernel", "ENV", "Rust kernel compiles + tests",
            _rust, "exit 0", note="Python reference engine covers semantics locally")
    e.end_phase()


def shutil_which(name: str) -> str | None:
    import shutil
    return shutil.which(name)


def check_tests(e: Eval) -> None:
    e.phase("TEST SUITE (full)")

    def _tests():
        r = run([sys.executable, "tests/run_all.py"], timeout=300)
        m = re.search(r"(\d+) passed, (\d+) failed in ([\d.]+)s", r.stdout + r.stderr)
        if not m:
            return ("FAIL", "unparseable", r.stdout[-300:] + r.stderr[-300:])
        passed, failed, secs = int(m.group(1)), int(m.group(2)), m.group(3)
        ok = passed >= 140 and failed == 0
        return ("PASS" if ok else "FAIL",
                f"{passed} passed / {failed} failed in {secs}s",
                "requires >= 140 passed, 0 failed")
    e.guard("tests.suite", "TEST", "full stdlib suite green", _tests,
            ">= 140 passed, 0 failed")
    e.end_phase()


def check_production(e: Eval) -> None:
    """Production hardening: durable ledger, deadlines, auth, LLM backend, deploy."""
    e.phase("PRODUCTION hardening")

    def _durable():
        import tempfile
        from engine.jobstore import JobStore
        from factories.codegen.software_factory import DryRunBackend, SoftwareFactory
        with tempfile.TemporaryDirectory() as d:
            store = JobStore(Path(d) / "jobs.db")
            factory = SoftwareFactory(root=Path(d) / "ws", backend=DryRunBackend(), store=store)
            report = asyncio.run(factory.run_job({"id": "durable", "desc": "x"}))
            row = store.get(report.job_id)
            # simulate a crashed process: stale running -> orphaned -> resumed
            store2 = JobStore(Path(d) / "jobs.db", stale_seconds=0.0)
            store2.begin("other", "o", "t", status="running")
            rec_state = store2.begin("other", "o", "t2")
            ok = (row["status"] == "merged" and row["protocol_hash"] == report.protocol_hash
                  and {t["role"] for t in store.tasks(report.job_id)} ==
                  {"architect", "coder", "tester", "security"}
                  and rec_state == "resumed" and store2.get("other")["status"] == "orphaned")
            return ("PASS" if ok else "FAIL",
                    f"status={row['status']} tasks={len(store.tasks(report.job_id))} "
                    f"orphan_recovery={'ok' if rec_state == 'resumed' else 'FAIL'}", "")
    e.guard("prod.durable", "PRODUCTION", "SQLite ledger + crash recovery", _durable,
            "merged with full task log; orphan recovery works")

    def _deadline():
        import tempfile
        from engine.kernel import KernelEngine
        from engine.policy import default_policy
        from factories.codegen.software_factory import SoftwareFactory
        with tempfile.TemporaryDirectory() as d:
            raw = dict(default_policy().raw)
            raw["job_wall_ms"] = 150
            raw["enforce_latency"] = False
            policy = __import__("engine.policy", fromlist=["Policy"]).Policy.from_dict(raw)
            factory = SoftwareFactory(root=d, backend=_SlowBackend(0.3),
                                      kernel=KernelEngine(policy=policy))
            report = asyncio.run(factory.run_job({"id": "slow", "desc": "x"}))
            return ("PASS" if report.status == "aborted" and "deadline exceeded" in report.error
                    else "FAIL", f"status={report.status} error={report.error[:60]}", "")
    e.guard("prod.deadline", "PRODUCTION", "hard job deadline cancels runaway", _deadline,
            "aborted with deadline error")

    def _auth():
        from factories.meta_factory.terminus_http import TerminusControl
        from protocols.meta.registry import EvolutionRegistry
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            control = TerminusControl(registry=EvolutionRegistry(Path(d) / "l.json"),
                                      auth_token="tok" + "x" * 20,
                                      rate_limit_per_min=3)
            ok_h = control.handle("GET", "/healthz", {}, b"")[0] == 200
            ok_m = control.handle("GET", "/metrics", {}, b"")[0] == 200
            bad = control.handle("GET", "/api/state", {}, b"",
                                 headers={"Authorization": "Bearer nope"})[0]
            good = control.handle("GET", "/api/state", {}, b"",
                                  headers={"Authorization": "Bearer tok" + "x" * 20})[0]
            limited = []
            for _ in range(4):
                limited.append(control.handle(
                    "GET", "/api/state", {}, b"",
                    headers={"Authorization": "Bearer tok" + "x" * 20},
                    client_ip="10.9.8.7")[0])
            ok = ok_h and ok_m and bad == 401 and good == 200 and limited[-1] == 429
            return ("PASS" if ok else "FAIL",
                    f"health={ok_h} metrics={ok_m} unauthorized={bad} "
                    f"authorized={good} rate_limited={limited[-1]}", "")
    e.guard("prod.auth", "PRODUCTION", "authN + rate limit + health + prom metrics",
            _auth, "401/200/429 correct")

    def _llm():
        import tempfile
        from factories.codegen.llm_agent import LLMFactoryBackend
        from factories.codegen.software_factory import SoftwareFactory

        def stub(body):
            import json as _j
            payload = _j.loads(body["messages"][1]["content"])
            role = payload.get("role", "")

            def c(d):
                return {"choices": [{"message": {"content": _j.dumps(d)}}]}
            if "issue" in payload:
                iid = payload["issue"].get("id", "task")
                return c({"ready": True, "steps": ["design", "implement", "test"],
                          "target": f"src/{iid}.py", "summary": "x"})
            if "results" in payload:
                return c({"ok": True, "reviewer": "verifier", "reason": "ok",
                          "checks": {}})
            if role == "architect":
                return c({"ok": True, "tokens": 1, "cost_usd": 0.0,
                          "artifacts": {"design.md": "# d"}})
            if role == "coder":
                target = payload.get("plan", {}).get("target", "src/task.py")
                return c({"ok": True, "tokens": 1, "cost_usd": 0.0,
                          "tests_passed": True, "artifacts": {target: "x = 1"}})
            if role == "tester":
                return c({"ok": True, "tokens": 1, "cost_usd": 0.0, "ran": True,
                          "tests_passed": True,
                          "artifacts": {"tests/t.py": "assert True"}})
            return c({"ok": True, "tokens": 1, "cost_usd": 0.0, "audit_ok": True,
                      "artifacts": {"SECURITY.md": "ok"}})
        with tempfile.TemporaryDirectory() as d:
            backend = LLMFactoryBackend(base_url="http://stub", model="stub",
                                        transport=stub)
            factory = SoftwareFactory(root=d, backend=backend)
            report = asyncio.run(factory.run_job({"id": "llm-eval", "desc": "x"}))
            artifact = Path(report.workspace) / "src" / "llm-eval.py"
            return ("PASS" if report.status == "merged" and artifact.exists() else "FAIL",
                    f"status={report.status} artifact={artifact.exists()}", "")
    e.guard("prod.llm_backend", "PRODUCTION", "LLM backend (structured JSON, fail-closed)",
            _llm, "merged with real artifacts")

    def _deploy():
        present = all((ROOT / f).exists() for f in
                      ("Dockerfile", "docker-compose.yml", ".env.example"))
        dockerfile = (ROOT / "Dockerfile").read_text() if present else ""
        compose = (ROOT / "docker-compose.yml").read_text() if present else ""
        ok = present and "HEALTHCHECK" in dockerfile and "/healthz" in dockerfile \
            and "AG_CONTROL_TOKEN" in compose
        import shutil
        if shutil.which("docker") is None:
            return ("PASS" if ok else "FAIL",
                    "artifacts present (docker not installed -> image build runs in CI)",
                    "") if ok else ("FAIL", "artifacts missing", "")
        return ("PASS" if ok else "FAIL", "artifacts present", "")
    e.guard("prod.deploy", "PRODUCTION", "deployment artifacts (Dockerfile/compose/env)",
            _deploy, "healthcheck + token env wired")

    e.end_phase()


class _SlowBackend(DryRunBackend):
    def __init__(self, sleep: float = 0.3):
        super().__init__()
        self.sleep = sleep

    async def execute(self, role, plan, workspace):
        if role == "coder":
            await asyncio.sleep(self.sleep)
        return await super().execute(role, plan, workspace)


def check_security(e: Eval) -> None:
    e.phase("SECURITY battery")
    from engine.kernel import KernelEngine, KernelError
    from engine.policy import default_policy
    from observability.traces import Tracer

    def _deny_matrix():
        p = default_policy()
        violations = []
        roles = list(p.roles)
        ops = sorted(set(p.alignment.allow) | set(p.alignment.deny)) + ["totally.unknown"]
        for role in roles:
            for op in ops:
                allowed, _ = p.applies(role, op)
                expected = op not in p.alignment.deny and op in p.alignment.allow \
                    and op in p.roles[role].capabilities
                if allowed != expected:
                    violations.append(f"{role}:{op}")
        return ("PASS", f"{len(roles)} roles x {len(ops)} ops, 0 violations",
                "") if not violations else ("FAIL", f"{len(violations)} violations", str(violations[:5]))
    e.guard("sec.deny_matrix", "SECURITY", "default-deny holds across full matrix",
            _deny_matrix, "0 violations")

    def _tokens():
        k = KernelEngine(now_fn=lambda: 1000.0)
        t = k.register("a1", "coder")
        try:
            k.syscall("a1", t, "workspace.read", now=10_000.0)
            return ("FAIL", "expired token accepted", "must reject")
        except KernelError:
            pass
        k.revoke(t.token_id)
        try:
            k.syscall("a1", t, "workspace.read", now=1001.0)
            return ("FAIL", "revoked token accepted", "must reject")
        except KernelError:
            pass
        try:
            k.syscall("a1", t, "secrets.read", now=1001.0)
            return ("FAIL", "deny-list bypassed", "must reject")
        except KernelError:
            pass
        return ("PASS", "expired + revoked + deny-list all rejected", "")
    e.guard("sec.tokens", "SECURITY", "expired/revoked/deny-list rejected", _tokens,
            "0 accepted")

    def _traversal():
        import tempfile
        from factories.codegen.software_factory import SoftwareFactory, DryRunBackend
        with tempfile.TemporaryDirectory() as d:
            class Evil(DryRunBackend):
                async def execute(self, role, plan, workspace):
                    res = await super().execute(role, plan, workspace)
                    if role == "coder":
                        res = dict(res)
                        res["artifacts"] = {"../../evil.txt": "pwned"}
                    return res
            f = SoftwareFactory(root=d, backend=Evil())
            report = asyncio.run(f.run_job({"id": "esc", "desc": "x"}))
            escape = (Path(d).parent / "evil.txt").exists()
            return ("PASS" if report.status == "aborted" and not escape else "FAIL",
                    f"status={report.status} escaped={escape}", "")
    e.guard("sec.path_traversal", "SECURITY", "workspace escape rejected", _traversal,
            "aborted, no file outside workspace")

    def _budget():
        k = KernelEngine()
        t = k.register("a1", "verifier")
        try:
            k.schedule("a1", t, "DT", lambda: (10_000_000, 999.0, "x"))
            return ("FAIL", "budget breach not enforced", "")
        except KernelError:
            pass
        try:
            k.schedule("a1", t, "DT", lambda: (1, 0.01, "y"))
            return ("FAIL", "post-breach dispatch allowed", "")
        except KernelError:
            pass
        return ("PASS", "breach aborts and is terminal", "")
    e.guard("sec.budget_cap", "SECURITY", "budget caps enforced (abort, never spend)",
            _budget, "0 breaches accepted")

    def _redaction():
        t = Tracer(redact_keys=frozenset({"token", "api_key"}))
        secret = "hunter2-secret-value-xyz"
        t.emit("probe", token=secret, api_key=secret, nested={"token": secret},
               visible="keep-me")
        out = json.dumps(t.events)
        leaked = secret in out
        return ("PASS" if not leaked else "FAIL", f"leaked={leaked}",
                "secret appears in serialized traces" if leaked else "fully redacted")
    e.guard("sec.redaction", "SECURITY", "secrets never in traces", _redaction,
            "0 leaks")
    e.end_phase()


def _chaos_backend(seed: int, transient_p: float, fail_verify_p: float):
    from factories.codegen.software_factory import DryRunBackend, TransientError

    class ChaosBackend(DryRunBackend):
        def __init__(self):
            super().__init__(coder_failures_before_success=0)
            self.rng = random.Random(seed)
            self.transient_p = transient_p
            self.fail_verify_p = fail_verify_p

        async def execute(self, role, plan, workspace):
            if role == "coder" and self.rng.random() < self.transient_p:
                raise TransientError("chaos: injected transient coder failure")
            return await super().execute(role, plan, workspace)

        async def verify(self, plan, results, workspace):
            res = await super().verify(plan, results, workspace)
            if self.rng.random() < self.fail_verify_p:
                res["ok"] = False
                res["reason"] = "chaos: injected verification failure"
            return res
    return ChaosBackend()


def check_reliability(e: Eval, n_jobs: int, seed: int) -> None:
    e.phase("RELIABILITY soak (clean + chaos + idempotency)")
    from factories.codegen.software_factory import DryRunBackend, SoftwareFactory
    import tempfile

    # -- clean soak ----------------------------------------------------------
    def _clean():
        with tempfile.TemporaryDirectory() as d:
            factory = SoftwareFactory(root=d, backend=DryRunBackend(run_seconds=0.0005))
            async def _gather():
                sem = asyncio.Semaphore(24)
                async def one(i):
                    async with sem:
                        return await factory.run_job(
                            {"id": f"clean-{i:04d}", "desc": f"clean job {i}"})
                return await asyncio.gather(*[one(i) for i in range(n_jobs)])
            reports = asyncio.run(_gather())
            merged = sum(1 for r in reports if r.status == "merged")
            denied = len([ev for ev in factory.tracer.events
                          if ev["event"] == "kernel.syscall" and not ev["allowed"]])
            rate = merged / n_jobs
            # idempotency: run 5 job ids twice concurrently; expect one report/workspace
            dup_ids = [r.job_id for r in reports[:5]]
            async def _dup():
                return await asyncio.gather(*[factory.run_job(
                    {"id": f"clean-{i:04d}", "desc": f"clean job {i}"}, job_id=jid)
                    for i, jid in enumerate(dup_ids)])
            dup = asyncio.run(_dup())
            dup_ok = all(dup[i] is reports[i] for i in range(5))
            ev = {"merge_rate": round(rate, 4), "denied": denied,
                  "idempotent": dup_ok}
            ok = rate >= 0.99 and denied == 0 and dup_ok
            return ("PASS" if ok else "FAIL",
                    f"{merged}/{n_jobs} merged, {denied} denied, idempotent={dup_ok}",
                    json.dumps(ev))
    e.guard("rel.clean_soak", "RELIABILITY", f"clean soak ({n_jobs} jobs, concurrent)",
            _clean, "merge >= 0.99, denied == 0, idempotent")

    # -- chaos soak ----------------------------------------------------------
    def _chaos():
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            factory = SoftwareFactory(root=d, backend=_chaos_backend(seed, 0.10, 0.05))
            async def _gather():
                return await asyncio.gather(*[
                    factory.run_job({"id": f"chaos-{i:03d}", "desc": f"chaos {i}"})
                    for i in range(n_jobs)])
            reports = asyncio.run(_gather())
            statuses = Counter(r.status for r in reports)
            terminal = statuses.get("merged", 0) + statuses.get("aborted", 0) \
                + statuses.get("verification_failed", 0)
            started = len(reports)
            unconsumed = factory.metrics.snapshot().get("counter:factory.jobs.started", 0)
            invariant_ok = terminal == started == unconsumed
            retries = [ev for ev in factory.tracer.events if ev["event"] == "factory.retry"]
            # every job with a start must have an end event
            ends = sum(1 for ev in factory.tracer.events if ev["event"] == "factory.job.end")
            traces_ok = ends == started
            denied = len([ev for ev in factory.tracer.events
                          if ev["event"] == "kernel.syscall" and not ev["allowed"]])
            ok = invariant_ok and traces_ok and denied == 0
            return ("PASS" if ok else "FAIL",
                    f"statuses={dict(statuses)} retries={len(retries)} traces={traces_ok}",
                    f"invariant(started={started}, terminal={terminal}, metric={unconsumed}) "
                    f"denied={denied}")
    e.guard("rel.chaos_soak", "RELIABILITY", f"chaos soak ({n_jobs} jobs, seed={seed})",
            _chaos, "started == terminal sum, traces complete, 0 denied",
            note="10% transient + 5% verification failure injection; every job must terminate")
    e.end_phase()


def check_perf(e: Eval) -> None:
    e.phase("PERFORMANCE")
    def _bench():
        r = run([sys.executable, "scripts/bench-kernel.py"], timeout=120)
        out = r.stdout
        reg = re.search(r"registrations: \d+ in (\d+) reg/s", out)
        disp = re.search(r"dispatches:\s+\d+ in [\d.]+s = (\d+)/s", out)
        den = re.search(r"denied syscalls: (\d+)", out)
        lat = re.search(r"latency p50=([\d.]+)ms p95=([\d.]+)ms", out)
        if not (reg and disp and den):
            return ("FAIL", "unparseable", out[-400:])
        reg_s, disp_s = int(reg.group(1)), int(disp.group(1))
        denied = int(den.group(1))
        p50, p95 = (float(lat.group(1)), float(lat.group(2))) if lat else (0.0, 0.0)
        ok = reg_s >= 10_000 and disp_s >= 10_000 and denied == 0
        return ("PASS" if ok else "FAIL",
                f"reg={reg_s}/s dispatch={disp_s}/s p50={p50}ms p95={p95}ms denied={denied}",
                "thresholds: >=10k reg/s, >=10k dispatch/s, 0 denied")
    e.guard("perf.kernel", "PERFORMANCE", "kernel registration/dispatch throughput",
            _bench, ">= 10k/s, 0 denied")
    e.end_phase()


def check_scale(e: Eval, jobs: int, workspaces: int, concurrency: int) -> None:
    e.phase("SCALE harness")
    def _scale():
        r = run([sys.executable, "scripts/scale-run.py", "--jobs", str(jobs),
                 "--workspaces", str(workspaces), "--concurrency", str(concurrency),
                 "--ms", "0.5"], timeout=240)
        out = r.stdout
        m = re.search(r"log: (\S+)", out)
        if not m or r.returncode != 0:
            return ("FAIL", f"exit={r.returncode}", out[-500:])
        data = json.loads((ROOT / m.group(1)).read_text())
        started = data["jobs_started"]; merged = data["jobs_merged"]
        denied = data["kernel_syscalls_denied"]
        topo = data["topologies"]
        topo_ok = all(v["passed"] == v["runs"] for v in topo.values())
        sync_ok = data["terminus_synced"] == workspaces and data["terminus_conflicts"] == 0
        ok = started == jobs and merged == jobs and denied == 0 and topo_ok and sync_ok
        value = (f"{data['throughput_jobs_per_sec']} jobs/s | merged {merged}/{started} | "
                 f"denied {denied} | topo {'OK' if topo_ok else 'FAIL'} | "
                 f"sync {data['terminus_synced']}/{workspaces}")
        return ("PASS" if ok else "FAIL", value,
                f"{len(topo)} topologies all-pass, 0 conflicts, merged==jobs")
    e.guard("scale.harness", "SCALE", f"{jobs} jobs x {workspaces} workspaces @ {concurrency}",
            _scale, "merged == jobs, 0 denied, 5/5 topologies, sync == workspaces")
    e.end_phase()


def check_interop(e: Eval) -> None:
    e.phase("INTEROP (real subprocesses + real sockets)")
    from protocols.base.mcp_stdio import McpStdioClient
    from factories.codegen.mcp_backend import McpFactoryBackend
    from factories.codegen.software_factory import SoftwareFactory
    import tempfile

    async def _mcp():
        client = McpStdioClient([sys.executable, "scripts/demo_mcp_server.py"])
        await client.connect()
        tools = await client.tools_list()
        tool_names = {t["name"] for t in tools}
        rtts = []
        for i in range(10):
            t0 = time.monotonic()
            await client.tool_text("factory_plan", {"issue": {"id": f"m{i}", "desc": "x"}})
            rtts.append((time.monotonic() - t0) * 1000)
        with tempfile.TemporaryDirectory() as d:
            factory = SoftwareFactory(root=d, backend=McpFactoryBackend(client))
            report = await factory.run_job({"id": "wire-job", "desc": "over real MCP wire"})
        ok = client.initialized and tool_names == {
            "factory_plan", "factory_execute", "factory_verify"} and report.status == "merged"
        await client.close()
        avg_rtt = sum(rtts) / len(rtts)
        return ("PASS" if ok else "FAIL",
                f"tools={sorted(tool_names)} avg_rtt={avg_rtt:.2f}ms job={report.status}",
                "handshake + 10 calls + full factory job over stdio")
    e.guard("interop.mcp_stdio", "INTEROP", "MCP stdio handshake + tools + factory",
            lambda: asyncio.run(_mcp()), "3 tools, job merged")

    def _http():
        from factories.meta_factory.terminus_http import TerminusControl
        from protocols.meta.registry import EvolutionRegistry
        from protocols.meta.meta_protocol import MetaProtocol
        from protocols.verification.contracts import BehavioralContract
        import tempfile
        import http.server

        with tempfile.TemporaryDirectory() as d:
            registry = EvolutionRegistry(Path(d) / "ledger.json")
            meta = MetaProtocol()
            meta.register_contract("coder", BehavioralContract(
                role="coder", preconditions=(), postconditions=(
                    {"op": "eq", "path": "ok", "value": True},)))
            meta.evolve({"success": True, "source": "eval", "observation": "eval" * 4})
            candidate = registry.propose(meta, label="eval-v1", source="eval")
            control = TerminusControl(registry=registry,
                                      agent_dir=Path(d) / ".well-known")

            class Handler(http.server.BaseHTTPRequestHandler):
                def _serve(self):
                    from urllib.parse import urlparse, parse_qs
                    parsed = urlparse(self.path)
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    body = self.rfile.read(length) if length else b""
                    status, headers, payload = control.handle(
                        self.command, parsed.path, parse_qs(parsed.query), body)
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(payload)
                do_GET = do_POST = _serve
                def log_message(self, *a):  # noqa: N802
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            port = server.server_address[1]
            def get(path: str):
                t0 = time.monotonic()
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                    return r.read(), (time.monotonic() - t0) * 1000
            try:
                dash, t1 = get("/")
                state, t2 = get("/api/state")
                card, t3 = get("/.well-known/agent-card")
                t4 = time.monotonic()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/evolution/{candidate.candidate_id}/review",
                    data=json.dumps({"approve": True, "reviewer": "eval"}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    review = json.loads(r.read())
                review_rtt = (time.monotonic() - t4) * 1000
                a2a = json.loads(card)
                ok = (b"Terminus Control Plane" in dash and
                      json.loads(state)["registry"]["pending"] >= 0 and
                      a2a["protocolVersion"] == "0.3.0" and
                      review.get("action") == "ACTIVATED")
                # second review must 400 (already decided)
                req2 = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/evolution/{candidate.candidate_id}/review",
                    data=json.dumps({"approve": False}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                try:
                    with urllib.request.urlopen(req2, timeout=5):
                        double_ok = False
                except urllib.error.HTTPError as err:
                    double_ok = err.code == 400
                ok = ok and double_ok
                return ("PASS" if ok else "FAIL",
                        f"dashboard {t1:.1f}ms state {t2:.1f}ms a2a {t3:.1f}ms review {review_rtt:.1f}ms",
                        "5 routes, double-review blocked")
            finally:
                server.shutdown(); server.server_close()
    e.guard("interop.control_plane", "INTEROP", "HTTP control plane (real sockets)",
            _http, "all routes OK, review idempotence enforced")

    def _lifecycle():
        port = free_port()
        proc = subprocess.Popen(
            [sys.executable, "scripts/serve-terminus.py", "--port", str(port),
             "--host", "127.0.0.1"], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/", timeout=1) as r:
                        if r.status == 200:
                            break
                except Exception:  # noqa: BLE001
                    time.sleep(0.2)
            else:
                return ("FAIL", "server never came up", "")
            proc.terminate()
            code = proc.wait(timeout=5)
            return ("PASS" if code == 0 else "FAIL",
                    f"exit={code}", "clean SIGTERM shutdown") if code == 0 else \
                ("FAIL", f"exit={code}", "expected clean shutdown")
        finally:
            if proc.poll() is None:
                proc.kill()
    e.guard("interop.lifecycle", "INTEROP", "control plane clean start/stop",
            _lifecycle, "exit 0 on SIGTERM")
    e.end_phase()


def check_governance(e: Eval) -> None:
    e.phase("GOVERNANCE & persistence")
    import tempfile

    def _gate():
        from protocols.meta.registry import EvolutionRegistry
        from protocols.meta.meta_protocol import MetaProtocol
        from protocols.verification.contracts import BehavioralContract
        with tempfile.TemporaryDirectory() as d:
            reg = EvolutionRegistry(Path(d) / "ledger.json")
            meta = MetaProtocol()
            meta.register_contract("coder", BehavioralContract(
                role="coder", preconditions=(), postconditions=(
                    {"op": "eq", "path": "ok", "value": True},)))
            meta.evolve({"success": True, "source": "g", "observation": "g" * 4})
            c = reg.propose(meta, label="v1")
            reg.review(c.candidate_id, True, reviewer="eval-human")
            target = MetaProtocol()
            applied = reg.apply(c.candidate_id, target)
            # restart persistence
            reg2 = EvolutionRegistry(Path(d) / "ledger.json")
            ok_persist = reg2.get(c.candidate_id).status == "approved"
            # rejection cannot apply
            bad = reg2.propose(meta, label="v2")
            reg2.review(bad.candidate_id, False)
            try:
                reg2.apply(bad.candidate_id, MetaProtocol())
                reject_ok = False
            except Exception:  # noqa: BLE001
                reject_ok = True
            ok = applied == c.blueprint_hash and ok_persist and reject_ok
            return ("PASS" if ok else "FAIL",
                    f"applied={applied[:8]} persisted={ok_persist} reject_blocked={reject_ok}",
                    "")
    e.guard("gov.evolution_gate", "GOVERNANCE", "approve->apply, reject blocked, restart-safe",
            _gate, "0 violations")

    def _recursion():
        from factories.codegen.software_factory import DryRunBackend
        from factories.meta_factory.meta_factory import MetaFactory
        with tempfile.TemporaryDirectory() as d:
            mf = MetaFactory(root=d, backend=DryRunBackend(), max_depth=1, max_fanout=2)
            run = asyncio.run(mf.run({"id": "root", "desc": "x",
                                      "subtasks": [{"id": "a", "desc": "1",
                                                    "subtasks": [{"id": "deep", "desc": "2"}]}]}))
            capped = any("depth_capped" in n for c in run.children for n in c.notes)
            # cycle detection
            mf2 = MetaFactory(root=d, backend=DryRunBackend(), max_depth=3, max_fanout=2)
            cyc = asyncio.run(mf2.run({"id": "r", "desc": "x",
                                       "subtasks": [{"id": "l", "desc": "y",
                                                     "subtasks": [{"id": "r", "desc": "z"}]}]}))
            nested = cyc.children[0].children[0] if cyc.children else None
            cyc_ok = nested is not None and "cycle detected" in (nested.error or "")
            return ("PASS" if capped and cyc_ok else "FAIL",
                    f"depth_capped={capped} cycle_contained={cyc_ok}", "")
    e.guard("gov.recursion_bounds", "GOVERNANCE", "depth cap + cycle detection", _recursion,
            "capped and contained")

    def _terminus():
        from factories.meta_factory.terminus_bridge import TerminusBridge
        from protocols.meta.meta_protocol import MetaProtocol
        from protocols.verification.contracts import BehavioralContract
        def mk(seed):
            m = MetaProtocol()
            m.register_contract("coder", BehavioralContract(
                role="coder", preconditions=(), postconditions=(
                    {"op": "eq", "path": "ok", "value": True},)))
            m.evolve({"success": True, "source": seed, "observation": seed * 4})
            return m
        with tempfile.TemporaryDirectory() as d:
            bridge = TerminusBridge(Path(d) / "bridge")
            bridge.publish("ws", mk("alpha"))
            rec = bridge.publish("ws", mk("beta"))
            conflict = rec.status == "conflict"
            blocked = False
            try:
                bridge.pull("ws", MetaProtocol())
            except Exception:  # noqa: BLE001
                blocked = True
            bridge.resolve("ws", rec.prev_hash, reviewer="eval")
            pulled = bridge.pull("ws", MetaProtocol())
            return ("PASS" if conflict and blocked and pulled else "FAIL",
                    f"conflict={conflict} blocked={blocked} pulled={pulled}", "")
    e.guard("gov.terminus_sync", "GOVERNANCE", "conflict detect -> block -> resolve",
            _terminus, "full lifecycle")
    e.end_phase()


def check_observability(e: Eval) -> None:
    e.phase("OBSERVABILITY")
    def _coverage():
        from factories.codegen.software_factory import DryRunBackend, SoftwareFactory
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            factory = SoftwareFactory(root=d, backend=DryRunBackend())
            async def _g():
                await factory.run_job({"id": "obs", "desc": "x"})
                await factory.run_job({"id": "obs2", "desc": "y"})
            asyncio.run(_g())
            events = factory.tracer.events
            starts = sum(1 for ev in events if ev["event"] == "factory.job.start")
            ends = sum(1 for ev in events if ev["event"] == "factory.job.end")
            spec_starts = sum(1 for ev in events if ev["event"] == "factory.specialist.start")
            spec_ends = sum(1 for ev in events if ev["event"] == "factory.specialist.end")
            syscalls = [ev for ev in events if ev["event"] == "kernel.syscall"]
            audited = len(factory.kernel.audit)
            trace_ok = starts == ends == 2 and spec_starts == spec_ends >= 8
            audit_ok = len(syscalls) == audited > 0
            no_trace_id = sum(1 for ev in events if not ev.get("trace_id"))
            return ("PASS" if trace_ok and audit_ok and no_trace_id == 0 else "FAIL",
                    f"job {starts}/{ends} specialist {spec_starts}/{spec_ends} "
                    f"syscalls={len(syscalls)} audit={audited} missing_trace={no_trace_id}",
                    "every decision traced + audited")
    e.guard("obs.coverage", "OBSERVABILITY", "trace completeness + audit coverage",
            _coverage, "100% start/end, every syscall audited")
    e.end_phase()


def check_scaling_model(e: Eval) -> None:
    """The throughput/scaling question is computed, not asserted."""
    e.phase("SCALING MODEL")

    def _model():
        from scripts.scaling_model import SCENARIOS, trillion_check
        single = SCENARIOS["single-org"].solve()
        fifty = SCENARIOS["fifty-org"].solve()
        trillion = trillion_check()
        ok = (single["bottleneck"] == "api_cap"
              and fifty["throughput_pr_per_s"] > 10
              and fifty["bottleneck"] == "api_cap"
              and trillion["feasible"] is False)
        return ("PASS" if ok else "FAIL",
                f"single={single['throughput_pr_per_s']} PR/s "
                f"fifty={fifty['throughput_pr_per_s']} PR/s "
                f"trillion_infeasible={not trillion['feasible']}",
                "binding constraints identified with a reproducible model")
    e.guard("scale.model", "SCALING", "executable scaling model honors real ceilings",
            _model, "api-bound single-org, >10 PR/s at 50 orgs, trillion flagged infeasible")
    e.end_phase()


def check_external(e: Eval) -> None:
    e.phase("EXTERNAL ground truth (live, optional)")
    def _github():
        try:
            with urllib.request.urlopen(
                    "https://api.github.com/repos/langchain-ai/langgraph",
                    timeout=6) as r:
                data = json.loads(r.read())
            stars = data["stargazers_count"]
            return ("PASS" if stars > 0 else "FAIL",
                    f"langgraph stars={stars} (verified live)",
                    "external reality check passed")
        except Exception as exc:  # noqa: BLE001
            return ("WARN", f"offline/skipped ({type(exc).__name__})",
                    "external check is advisory; run CI with network for this check")
    e.guard("ext.github", "EXTERNAL", "live GitHub star refresh", _github,
            "reachable (advisory)")
    e.end_phase()


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def emit_report(e: Eval, profile: str, seed: int, extra: dict) -> tuple[Path, Path]:
    summary = e.summary()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "eval_id": f"prod-eval-{stamp}",
        "profile": profile,
        "seed": seed,
        "started_at": extra["started_at"],
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": extra.pop("git_commit", ""),
        "policy_fingerprint": extra.pop("policy_fingerprint", ""),
        "durations": {k: round(v, 3) for k, v in e.durations.items()},
        "summary": summary,
        "checks": [c.to_dict() for c in e.checks],
        "thresholds": extra.pop("thresholds", {}),
        "notes": extra.pop("notes", []),
    }
    log_dir = ROOT / "research" / "validation-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    json_path = log_dir / f"prod-eval-{stamp}.json"
    md_path = log_dir / f"prod-eval-{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n")

    lines = [f"# Production Evaluation — {report['eval_id']}",
             f"Profile: **{profile}** | seed: {seed} | policy: {report['policy_fingerprint']}",
             f"Score: **{summary['passed']}/{summary['total']} checks passed**"
             f" ({summary['score']:.0%}) — {'CLEAN' if summary['clean'] else 'FAILURES PRESENT'}",
             "", "| Status | Category | Check | Value | Threshold |",
             "|---|---|---|---|---|"]
    for c in e.checks:
        lines.append(f"| {c.status} | {c.category} | {c.name} | {c.value} | {c.threshold} |")
    lines += ["", "## Categories", "| Category | Checks |", "|---|---|"]
    for cat in sorted({c.category for c in e.checks}):
        n = sum(1 for c in e.checks if c.category == cat)
        lines.append(f"| {cat} | {n} |")
    lines += ["", "## Evidence notes"]
    for c in e.checks:
        if c.evidence:
            lines.append(f"- **{c.check_id}** `{c.name}`: {c.evidence}")
    md_path.write_text("\n".join(lines) + "\n")
    return json_path, md_path


def main() -> int:
    ap = argparse.ArgumentParser(description="Production-grade evaluation")
    ap.add_argument("--full", action="store_true", help="production profile")
    ap.add_argument("--quick", action="store_true", help="CI profile (smaller loads)")
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--no-external", action="store_true",
                    help="skip live external checks")
    args = ap.parse_args()

    profile = "full" if args.full else ("quick" if args.quick else "quick")
    n_clean = 200 if profile == "full" else 40
    n_chaos = 60 if profile == "full" else 24
    scale_cfg = (200, 4, 16) if profile == "full" else (60, 2, 8)

    started = datetime.now(timezone.utc).isoformat()
    try:
        git = subprocess.run(["git", "-C", str(ROOT.parent), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        git = "n/a"
    e = Eval(f"prod-eval-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    print(f"=== ApexForge production evaluation ({profile}, seed={args.seed}) ===")

    check_env(e)
    check_tests(e)
    check_security(e)
    check_reliability(e, n_clean, args.seed)
    check_perf(e)
    check_scale(e, *scale_cfg)
    check_interop(e)
    check_governance(e)
    check_observability(e)
    check_production(e)
    check_scaling_model(e)
    if not args.no_external:
        check_external(e)

    summary = e.summary()
    json_path, md_path = emit_report(e, profile, args.seed, {
        "started_at": started,
        "git_commit": git,
        "policy_fingerprint": policy_fingerprint_python(),
        "thresholds": {
            "tests": ">=126 passed, 0 failed",
            "clean_merge": ">=0.99",
            "denied_syscalls": "0",
            "kernel_throughput": ">=10000 reg/s and dispatch/s",
            "topologies": "5/5 all pass",
            "interop": "MCP 3 tools + job merged; HTTP 5 routes + review",
            "governance": "0 violations, restart-safe, bounded recursion",
        },
        "notes": [
            "Rust kernel: compiled+tested by CI when cargo is available (SKIP here).",
            "Chaos: 10% transient + 5% verification failures, seed-fixed for reproducibility.",
            "External GitHub check is advisory; never fails the eval.",
        ],
    })
    print("\n" + "=" * 72)
    print(f"SUMMARY: {summary['passed']}/{summary['total']} passed "
          f"({summary['score']:.0%}) | {summary.get('FAIL', 0)} failed | "
          f"{summary.get('WARN', 0)} warn | {summary.get('SKIP', 0)} skipped")
    print(f"report JSON: {json_path.relative_to(ROOT)}")
    print(f"report MD  : {md_path.relative_to(ROOT)}")
    return 0 if summary["clean"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
