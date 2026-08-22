//! Multi-agent kernel scheduler (AIOS-grounded).
//!
//! Centralized queues per latency class (HRT/SRT/DT) as in AIOS, plus
//! default-deny capability checks, hard budget caps and an audit trail.
//! Runtime isolation (namespaces/cgroups/seccomp/Landlock) is applied by the
//! execution layer when a task is dequeued -- the kernel only enforces policy.

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

use crate::capability::{CapabilityToken, check};
use crate::core::alignment::AlignmentEnforcer;
use crate::core::audit::AuditLog;
use crate::policy::{LATENCY_CLASSES, MAX_RETRIES, RETRY_BACKOFF_MS};

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct AgentId(pub String);

#[derive(Clone, Debug)]
pub struct AgentPrimitive {
    pub id: AgentId,
    pub role: String,
    pub context: Vec<u8>, // semantic memory region (reserved)
    pub tokens_used: u64,
    pub cost_usd: u64, // centi-dollars to avoid float in policy checks
    pub wall_ms: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum LatencyClass {
    Hrt,
    Srt,
    Dt,
}

impl LatencyClass {
    pub fn parse(name: &str) -> Result<Self, String> {
        match name {
            "HRT" => Ok(Self::Hrt),
            "SRT" => Ok(Self::Srt),
            "DT" => Ok(Self::Dt),
            _ => Err(format!("unknown latency class: {name}")),
        }
    }

    pub fn max_ms(self) -> u64 {
        match self {
            Self::Hrt => LATENCY_CLASSES[0].2,
            Self::Srt => LATENCY_CLASSES[1].2,
            Self::Dt => LATENCY_CLASSES[2].2,
        }
    }
}

#[derive(Debug)]
pub struct DispatchOutcome {
    pub agent: AgentId,
    pub latency_class: LatencyClass,
    pub wall_ms: u64,
    pub tokens: u64,
    pub budget_breach: bool,
}

pub struct KernelScheduler {
    agents: Arc<Mutex<HashMap<AgentId, AgentPrimitive>>>,
    queues: Arc<Mutex<HashMap<LatencyClass, VecDeque<AgentId>>>>,
    alerter: AlignmentEnforcer,
    audit: Arc<Mutex<AuditLog>>,
}

impl KernelScheduler {
    pub fn new() -> Self {
        let mut queues = HashMap::new();
        queues.insert(LatencyClass::Hrt, VecDeque::new());
        queues.insert(LatencyClass::Srt, VecDeque::new());
        queues.insert(LatencyClass::Dt, VecDeque::new());
        Self {
            agents: Arc::new(Mutex::new(HashMap::new())),
            queues: Arc::new(Mutex::new(queues)),
            alerter: AlignmentEnforcer::default(),
            audit: Arc::new(Mutex::new(AuditLog::new())),
        }
    }

    /// Register an agent; a capability token is issued via `capability::issue`.
    pub fn register(&self, id: AgentId, role: &str) -> Result<(), String> {
        if crate::policy::role_caps(role).is_none() {
            return Err(format!("unknown role: {role}"));
        }
        // Default-deny: no capability until a token is granted explicitly.
        self.agents.lock().unwrap().insert(
            id.clone(),
            AgentPrimitive {
                id,
                role: role.to_string(),
                context: Vec::new(),
                tokens_used: 0,
                cost_usd: 0,
                wall_ms: 0,
            },
        );
        self.audit.lock().unwrap().record("kernel.register", &role, true);
        Ok(())
    }

    /// Schedule with a latency class. Enforcement at the syscall boundary:
    /// 1. token validity (short-lived, non-revoked)
    /// 2. alignment gate (default-deny allow-list + blanket deny-list)
    /// 3. budget check before enqueue
    pub fn schedule(&self, id: &AgentId, token: &CapabilityToken, class: LatencyClass,
                    now: u64, op: &str) -> Result<(), String> {
        self.alerter.enforce(&token.role, op)?;
        check(token, "kernel.schedule", now)?;

        let agents = self.agents.lock().unwrap();
        let agent = agents.get(id).ok_or_else(|| format!("unknown agent: {}", id.0))?;
        let (tokens, cost, wall) = crate::policy::role_budget(&agent.role).unwrap();
        if agent.tokens_used > tokens || agent.cost_usd > cost || agent.wall_ms > wall {
            return Err(format!("budget exhausted for {}", id.0));
        }

        let mut queues = self.queues.lock().unwrap();
        queues.get_mut(&class).unwrap().push_back(id.clone());
        self.audit.lock().unwrap().record(op, &id.0, true);
        Ok(())
    }

    /// Dequeue the highest-priority ready agent (HRT > SRT > DT).
    pub fn next(&self) -> Option<AgentId> {
        let mut queues = self.queues.lock().unwrap();
        for class in [LatencyClass::Hrt, LatencyClass::Srt, LatencyClass::Dt] {
            if let Some(id) = queues.get_mut(&class).unwrap().pop_front() {
                return Some(id);
            }
        }
        None
    }

    /// Charge usage after execution; returns true when the hard cap is hit.
    pub fn charge(&self, id: &AgentId, tokens: u64, cost_usd: u64, wall_ms: u64) -> bool {
        let mut agents = self.agents.lock().unwrap();
        let agent = agents.get_mut(id).expect("charged agent must be registered");
        agent.tokens_used += tokens;
        agent.cost_usd += cost_usd;
        agent.wall_ms += wall_ms;
        let (max_tokens, max_cost, max_wall) = crate::policy::role_budget(&agent.role).unwrap();
        let breach = agent.tokens_used > max_tokens
            || agent.cost_usd > max_cost
            || agent.wall_ms > max_wall;
        if breach {
            // Budget breach is terminal for the agent within this job: revoke.
            agent.tokens_used = max_tokens + 1; // marker: permanently exhausted
        }
        breach
    }

    pub fn agent(&self, id: &AgentId) -> Option<AgentPrimitive> {
        self.agents.lock().unwrap().get(id).cloned()
    }

    pub fn audit_len(&self) -> usize {
        self.audit.lock().unwrap().len()
    }

    pub const fn max_retries() -> u32 {
        MAX_RETRIES
    }

    pub fn backoff_ms(attempt: u32) -> u64 {
        RETRY_BACKOFF_MS[attempt.min(RETRY_BACKOFF_MS.len() - 1) as usize]
    }
}

impl Default for KernelScheduler {
    fn default() -> Self {
        Self::new()
    }
}
