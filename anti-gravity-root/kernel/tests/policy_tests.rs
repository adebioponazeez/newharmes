//! Policy invariants: the mirror of tests/test_policy_kernel.py.

use anti_gravity_kernel::policy::{POLICY_FINGERPRINT, applies, role_budget, role_caps};

#[test]
fn fingerprint_is_pinned() {
    assert_eq!(POLICY_FINGERPRINT.len(), 16);
    assert!(!POLICY_FINGERPRINT.chars().all(|c| c == '0'),
             "run scripts/sync-policy-fingerprint.py after policy.json changes");
}

#[test]
fn default_deny_blocks_ungranted_role() {
    let (allowed, reason) = applies("verifier", "workspace.write.scoped");
    assert!(!allowed);
    assert!(reason.contains("no grant"));
}

#[test]
fn blanket_deny_wins_even_with_grant() {
    let (allowed, reason) = applies("coder", "secrets.read");
    assert!(!allowed);
    assert!(reason.contains("deny-list"));
}

#[test]
fn coder_can_write_scoped() {
    assert!(applies("coder", "workspace.write.scoped").0);
}

#[test]
fn unknown_role_denied() {
    assert!(!applies("god", "kernel.schedule").0);
}

#[test]
fn unknown_syscall_denied() {
    assert!(!applies("coder", "shell.unsandboxed").0);
}

#[test]
fn budgets_are_defined_for_all_roles() {
    for (role, _) in anti_gravity_kernel::policy::ROLE_CAPS {
        assert!(role_caps(role).is_some());
        assert!(role_budget(role).is_some(), "missing budget for {role}");
    }
}

#[test]
fn latency_classes_sorted_by_priority() {
    let classes = anti_gravity_kernel::policy::LATENCY_CLASSES;
    assert_eq!(classes[0].1, 0);
    assert_eq!(classes[1].1, 1);
    assert_eq!(classes[2].1, 2);
}
