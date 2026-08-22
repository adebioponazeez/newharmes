//! Short-lived, least-privilege capability tokens (default-deny by design).

use std::time::{SystemTime, UNIX_EPOCH};

use crate::policy::{applies, CAPABILITY_TTL_SECS};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CapabilityToken {
    pub token_id: String,
    pub agent_id: String,
    pub role: String,
    pub nonce: String,
    pub issued_at: u64,
    pub expires_at: u64,
}

impl CapabilityToken {
    pub fn is_valid(&self, now: u64) -> bool {
        now < self.expires_at
    }
}

fn now_secs() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

/// Issue a token with TTL from policy. The caller supplies entropy for the
/// nonce (e.g. getrandom via the runtime sandbox); `token_id` may be derived
/// from the agent + nonce by the runtime.
pub fn issue(agent_id: &str, role: &str, nonce: &str) -> Result<CapabilityToken, String> {
    if role_caps_known(role) {
        let now = now_secs();
        Ok(CapabilityToken {
            token_id: format!("{agent_id}::{}", &nonce[..nonce.len().min(12)]),
            agent_id: agent_id.to_string(),
            role: role.to_string(),
            nonce: nonce.to_string(),
            issued_at: now,
            expires_at: now + CAPABILITY_TTL_SECS,
        })
    } else {
        Err(format!("unknown role: {role}"))
    }
}

fn role_caps_known(role: &str) -> bool {
    crate::policy::role_caps(role).is_some()
}

/// Gate check performed at the syscall boundary.
pub fn check(token: &CapabilityToken, op: &str, now: u64) -> Result<(), String> {
    if !token.is_valid(now) {
        return Err("token expired".to_string());
    }
    let (allowed, reason) = applies(&token.role, op);
    if allowed {
        Ok(())
    } else {
        Err(format!("denied: {reason}"))
    }
}
