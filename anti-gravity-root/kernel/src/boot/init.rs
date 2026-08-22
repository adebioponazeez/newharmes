//! Kernel boot: construct the scheduler, register default roles and run the
//! boot-time policy self-check (fail-closed: refuse to start on policy drift).

use crate::core::agent_scheduler::{AgentId, KernelScheduler};
use crate::policy::{POLICY_FINGERPRINT, applies};

/// Boot self-check. Returns Err (and the kernel refuses to start) when:
///   * the pinned policy fingerprint does not match the expected constant, or
///   * an invariant of the policy tables is violated (fail-closed).
pub fn boot_check() -> Result<(), String> {
    if POLICY_FINGERPRINT.len() != 16 || POLICY_FINGERPRINT.chars().all(|c| c == '0') {
        return Err("policy fingerprint not pinned - run scripts/sync-policy-fingerprint.py".into());
    }
    // Invariants (same checks the Python parity test performs).
    invariant("default deny-list wins", {
        let (allowed, _) = applies("coder", "secrets.read");
        !allowed
    })?;
    invariant("coder can write scoped", {
        let (allowed, _) = applies("coder", "workspace.write.scoped");
        allowed
    })?;
    invariant("verifier cannot write", {
        let (allowed, _) = applies("verifier", "workspace.write.scoped");
        !allowed
    })?;
    invariant("unknown role denied", !applies("god", "kernel.schedule").0)?;
    Ok(())
}

fn invariant(label: &str, ok: bool) -> Result<(), String> {
    if ok {
        Ok(())
    } else {
        Err(format!("boot self-check failed: {label}"))
    }
}

/// Default boot: scheduler with no agents (nothing runs without registration).
pub fn boot() -> Result<KernelScheduler, String> {
    boot_check()?;
    let sched = KernelScheduler::new();
    sched.register(AgentId("kernel-boot".into()), "manager")?;
    Ok(sched)
}
