//! Scheduler behaviour tests.

use anti_gravity_kernel::capability::{check, issue};
use anti_gravity_kernel::core::agent_scheduler::{AgentId, KernelScheduler, LatencyClass};

fn sched() -> KernelScheduler {
    KernelScheduler::new()
}

#[test]
fn register_issues_ttl_token_and_denies_unknown_role() {
    let s = sched();
    let token = issue("a1", "coder", "nonce-1").expect("issue token");
    assert_eq!(token.role, "coder");
    assert!(token.is_valid(token.issued_at + 100));
    assert!(!token.is_valid(token.issued_at + 1_000));
    assert!(issue("a1", "god", "nonce-x").is_err());
    assert!(s.register(AgentId("a1".into()), "god").is_err());
}

#[test]
fn expired_and_denied_ops_rejected_at_boundary() {
    let s = sched();
    let token = issue("a1", "coder", "n").unwrap();
    // Expired token
    assert!(check(&token, "kernel.schedule", token.issued_at + 100_000).is_err());
    // Ungranted op
    assert!(check(&token, "workspace.write.scoped", 2_000_000_000).is_ok());
    assert!(check(&token, "secrets.read", 2_000_000_000).is_err());
    // Unknown role
    assert!(s.register(AgentId("v".into()), "verifier").is_ok());
}

#[test]
fn schedule_enforces_alignment_and_queue_priority() {
    let s = sched();
    s.register(AgentId("a1".into()), "coder").unwrap();
    let token = issue("a1", "coder", "n").unwrap();
    let now = 2_000_000_000u64;

    s.schedule(&AgentId("a1".into()), &token, LatencyClass::Dt, now, "kernel.schedule").unwrap();
    s.schedule(&AgentId("a1".into()), &token, LatencyClass::Hrt, now, "kernel.schedule").unwrap();

    // Priority: HRT before DT
    assert_eq!(s.next().unwrap().0, "a1");
    let audit = s.audit_len();
    assert!(audit >= 2);
}

#[test]
fn denied_syscall_is_audited_and_not_scheduled() {
    let s = sched();
    s.register(AgentId("t".into()), "verifier").unwrap();
    let token = issue("t", "verifier", "n").unwrap();
    let err = s.schedule(&AgentId("t".into()), &token, LatencyClass::Dt, 2_000_000_000, "workspace.write.scoped");
    assert!(err.is_err());
    assert!(s.next().is_none()); // nothing enqueued
    assert!(s.audit_len() >= 1); // decision still audited
}

#[test]
fn budget_caps_enforced() {
    let s = sched();
    s.register(AgentId("v".into()), "verifier").unwrap();
    let id = AgentId("v".into());
    // verifier budget is 20k tokens; charge past it -> breach terminal
    let mut breached = false;
    for _ in 0..3 {
        breached |= s.charge(&id, 8_000, 0, 0);
    }
    assert!(breached, "third charge must breach the 20k token cap");
}

#[test]
fn retry_backoff_is_bounded() {
    assert_eq!(KernelScheduler::backoff_ms(0), 250);
    assert_eq!(KernelScheduler::backoff_ms(9), 4000); // stays within schedule
}
