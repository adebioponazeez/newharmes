//! Alignment gate at the syscall boundary (L1 module).

use crate::policy::{applies, is_on_list, ALIGNMENT_ALLOW, ALIGNMENT_DENY};

/// Policy enforcement point. In the deployable kernel this runs at the
/// seccomp/Landlock boundary; here it validates the same allow/deny lists so
/// policy decisions are inspectable and unit-testable without privileges.
#[derive(Default, Clone)]
pub struct AlignmentEnforcer {
    pub dry_run: bool,
}

impl AlignmentEnforcer {
    pub fn enforce(&self, role: &str, op: &str) -> Result<(), String> {
        let (allowed, reason) = applies(role, op);
        if allowed {
            Ok(())
        } else {
            Err(format!("alignment gate: {reason}"))
        }
    }

    pub fn check_deny_list(&self, op: &str) -> bool {
        is_on_list(&ALIGNMENT_DENY, op)
    }

    pub fn check_allow_list(&self, op: &str) -> bool {
        is_on_list(&ALIGNMENT_ALLOW, op)
    }
}
