//! Policy constants pinned to `kernel/policy.json`.
//!
//! `lint-policy`: `python3 ../scripts/sync-policy-fingerprint.py` rewrites
//! POLICY_FINGERPRINT from the canonical JSON.  CI fails if the tree is dirty
//! after running it (see tests + .github/workflows/ci.yml).

/// sha256(policy.json canonical form)[..16]. Keep in sync with engine/policy.py.
pub const POLICY_FINGERPRINT: &str = "f50168f93a055dd0";

/// Default-deny: an operation is allowed only if it is on the allow-list,
/// the role holds a matching grant, and it is not on the deny-list.
pub const DEFAULT_DENY: bool = true;

/// Short-lived capability tokens (seconds). Matches policy.json
/// `capability_ttl_seconds`.
pub const CAPABILITY_TTL_SECS: u64 = 900;

/// Maximum retries for transient backend failures (policy.json `max_retries`).
pub const MAX_RETRIES: u32 = 3;

/// Hard wall-clock deadline for one factory job, in milliseconds.
/// A runaway job is cancelled when this is exceeded (policy.json `job_wall_ms`).
pub const JOB_WALL_MS: u64 = 1_200_000;

/// Cancel work that exceeds its latency class (policy.json `enforce_latency`).
pub const ENFORCE_LATENCY: bool = true;

/// Retry backoff schedule in milliseconds (policy.json `retry_backoff_ms`).
pub const RETRY_BACKOFF_MS: [u64; 3] = [250, 1000, 4000];

/// Latency classes (AIOS-inspired HRT/SRT/DT): (name, priority, max_ms).
pub const LATENCY_CLASSES: [(&str, u8, u64); 3] = [
    ("HRT", 0, 100),
    ("SRT", 1, 1_000),
    ("DT", 2, 60_000),
];

/// Alignment allow-list (kernel-safe syscall boundary). Absolute deny-list wins.
pub const ALIGNMENT_ALLOW: [&str; 11] = [
    "kernel.register",
    "kernel.schedule",
    "protocol.send",
    "workspace.read",
    "workspace.write.scoped",
    "run_tests",
    "plan",
    "verify",
    "dispatch",
    "audit",
    "design",
];

/// Absolute deny-list. No role grant can override these.
pub const ALIGNMENT_DENY: [&str; 5] = [
    "network.external",
    "secrets.read",
    "workspace.write.outside_scope",
    "shell.unsandboxed",
    "identity.impersonate",
];

/// Role -> granted capabilities (mirrors policy.json `roles`).
pub const ROLE_CAPS: [(&str, &[&str]); 6] = [
    (
        "manager",
        &["kernel.register", "kernel.schedule", "protocol.send", "workspace.read",
          "plan", "verify", "dispatch", "audit"],
    ),
    (
        "architect",
        &["kernel.register", "kernel.schedule", "protocol.send", "workspace.read",
          "workspace.write.scoped", "design"],
    ),
    (
        "coder",
        &["kernel.register", "kernel.schedule", "protocol.send", "workspace.read",
          "workspace.write.scoped", "run_tests"],
    ),
    (
        "tester",
        &["kernel.register", "kernel.schedule", "protocol.send", "workspace.read",
          "run_tests"],
    ),
    (
        "security",
        &["kernel.register", "kernel.schedule", "protocol.send", "workspace.read",
          "run_tests", "audit"],
    ),
    (
        "verifier",
        &["kernel.register", "kernel.schedule", "protocol.send", "workspace.read",
          "verify", "run_tests"],
    ),
];

/// Per-role hard budgets: (tokens, cost_usd, wall_ms).
pub const ROLE_BUDGETS: [(&str, (u64, u64, u64)); 6] = [
    ("manager", (50_000, 200, 300_000)),
    ("architect", (40_000, 150, 240_000)),
    ("coder", (60_000, 250, 600_000)),
    ("tester", (30_000, 100, 300_000)),
    ("security", (30_000, 100, 300_000)),
    ("verifier", (20_000, 75, 180_000)),
];

pub fn role_caps(role: &str) -> Option<&'static [&'static str]> {
    ROLE_CAPS.iter().find(|(name, _)| *name == role).map(|(_, caps)| *caps)
}

pub fn role_budget(role: &str) -> Option<(u64, u64, u64)> {
    ROLE_BUDGETS.iter().find(|(name, _)| *name == role).map(|(_, b)| *b)
}

pub fn is_on_list(list: &[&str], op: &str) -> bool {
    list.contains(&op)
}

/// Default-deny decision: (allowed, reason).
pub fn applies(role: &str, op: &str) -> (bool, String) {
    if is_on_list(&ALIGNMENT_DENY, op) {
        return (false, format!("alignment deny-list: {op}"));
    }
    if DEFAULT_DENY && !is_on_list(&ALIGNMENT_ALLOW, op) {
        return (false, format!("alignment default=deny: {op} not in allow-list"));
    }
    match role_caps(role) {
        Some(caps) if caps.contains(&op) => (true, "granted".to_string()),
        Some(_) => (false, format!("role '{role}' has no grant: {op}")),
        None => (false, format!("unknown role: {role}")),
    }
}
