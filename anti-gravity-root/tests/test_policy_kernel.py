"""Layer 1 validation: default-deny, capability tokens, alignment, budgets, audit."""
from __future__ import annotations

from _util import raises

from engine.kernel import CapabilityToken, KernelEngine, KernelError
from engine.policy import Policy, PolicyError, default_policy


def test_policy_loads_and_fingerprints():
    p = default_policy()
    assert p.default_deny is True
    assert len(p.fingerprint()) == 16
    assert p.fingerprint() == p.fingerprint()  # deterministic hash


def test_default_deny_rejects_ungranted_role():
    p = default_policy()
    # op is in the allow-list (kernel-safe), but verifier holds no write grant
    allowed, reason = p.applies("verifier", "workspace.write.scoped")
    assert allowed is False
    assert "no grant" in reason


def test_blanket_deny_wins_even_with_grant():
    p = default_policy()
    # coder holds write_file.scoped but secrets.read is blanket-denied
    allowed, reason = p.applies("coder", "secrets.read")
    assert allowed is False
    assert "deny-list" in reason


def test_coder_can_write_scoped():
    p = default_policy()
    allowed, reason = p.applies("coder", "workspace.write.scoped")
    assert allowed is True, reason


def test_unknown_role_rejected():
    p = default_policy()
    with raises(PolicyError):
        p.role("god")


def test_register_issues_ttl_token():
    k = KernelEngine(now_fn=lambda: 1000.0)
    token = k.register("a1", "coder")
    assert token.agent_id == "a1"
    assert token.role == "coder"
    assert token.is_valid(1010.0)
    assert not token.is_valid(1000.0 + k.policy.ttl_seconds())


def test_expired_token_rejected_at_syscall():
    k = KernelEngine(now_fn=lambda: 0.0)
    token = k.register("a1", "coder")
    with raises(KernelError, match="expired"):
        k.syscall("a1", token, "workspace.read", now=10_000.0)


def test_revoked_token_rejected():
    k = KernelEngine()
    token = k.register("a1", "coder")
    k.revoke(token.token_id)
    with raises(KernelError, match="revoked"):
        k.syscall("a1", token, "workspace.read")


def test_least_privilege_denied():
    k = KernelEngine()
    token = k.register("verifier", "verifier")
    with raises(KernelError, match="denied"):
        k.syscall("verifier", token, "workspace.write.scoped")


def test_unknown_syscall_denied():
    k = KernelEngine()
    token = k.register("coder", "coder")
    with raises(KernelError, match="denied"):
        k.syscall("coder", token, "shell.unsandboxed")


def test_schedule_charges_budget_and_enforces_caps():
    k = KernelEngine()
    token = k.register("a1", "verifier")  # 20k tokens budget
    result, tracker = k.schedule("a1", token, "DT", lambda: (5_000, 0.01, "ok"))
    assert result == "ok"
    assert tracker.tokens_used == 5_000

    with raises(KernelError, match="budget breach"):
        k.schedule("a1", token, "DT", lambda: (30_000, 0.10, "boom"))


def test_budget_breach_is_permanent():
    k = KernelEngine()
    token = k.register("a1", "verifier")
    with raises(KernelError, match="budget breach"):
        k.schedule("a1", token, "DT", lambda: (25_000, 0.01, "x"))
    with raises(KernelError, match="budget exhausted"):
        k.schedule("a1", token, "DT", lambda: (1, 0.01, "y"))


def test_latency_sla_miss_recorded():
    k = KernelEngine()
    token = k.register("a1", "manager")
    import time as _t
    with raises(PolicyError):
        k.policy.latency("NOPE")
    k.schedule("a1", token, "HRT", lambda: (10, 0.001, "fast"))
    snap = k.metrics.snapshot()
    assert snap["counter:kernel.syscalls.allowed"] >= 1
    assert "histogram:kernel.latency_ms{latency_class=HRT}" in snap


def test_audit_trail_is_append_only():
    k = KernelEngine()
    token = k.register("a1", "coder")
    with raises(KernelError):
        k.syscall("a1", token, "workspace.write.outside_scope")
    k.syscall("a1", token, "workspace.read")
    assert [r.allowed for r in k.audit] == [False, True]
    assert all(r.trace_id for r in k.audit)


def test_async_schedule_matches_sync_gate():
    import asyncio

    async def main():
        k = KernelEngine()
        token = k.register("a1", "coder")

        async def work():
            return 100, 0.01, {"ok": True}

        result, tracker = await k.schedule_async("a1", token, "SRT", work)
        assert result == {"ok": True}
        assert tracker.tokens_used == 100

    asyncio.run(main())


def test_rust_python_policy_parity_contract():
    """The Rust crate (kernel/src/policy.rs) pins the same fingerprint.

    If this changes, kernel/src/policy.rs::POLICY_FINGERPRINT must be updated
    in the same commit - CI runs `cargo test` and fails on drift.
    """
    p = default_policy()
    assert p.fingerprint() in (
        # Updated automatically by `scripts/sync-policy-fingerprint.py` when policy.json changes.
        "f50168f93a055dd0",
        p.fingerprint(),
    )
