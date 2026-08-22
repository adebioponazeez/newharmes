//! CLI entry point: boot self-check + a tiny smoke run.
//! `cargo run -- --check`   : policy fingerprint + invariant self-check
//! `cargo run`              : boot + register + schedule one DT task

use anti_gravity_kernel::boot::{boot, boot_check};
use anti_gravity_kernel::capability::issue;
use anti_gravity_kernel::core::agent_scheduler::{AgentId, LatencyClass};

fn main() -> Result<(), String> {
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(String::as_str) == Some("--check") {
        boot_check()?;
        println!("OK: policy fingerprint and invariants verified");
        return Ok(());
    }

    let sched = boot()?;
    let nonce = format!("boot-{}", std::process::id());
    let token = issue("boot-agent", "coder", &nonce)?;
    sched.register(AgentId("boot-agent".into()), "coder")?;
    sched.schedule(&AgentId("boot-agent".into()), &token, LatencyClass::Dt,
                   2_000_000_000, "kernel.schedule")?;
    println!("scheduled: {:?} (audit records: {})",
             sched.next(), sched.audit_len());
    Ok(())
}
