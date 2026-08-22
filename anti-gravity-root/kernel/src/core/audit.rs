//! Append-only audit log (NFR: full audit trail, retention 90d by policy).

/// One record per kernel decision.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AuditRecord {
    pub seq: u64,
    pub op: String,
    pub principal: String,
    pub allowed: bool,
    pub epoch_secs: u64,
}

#[derive(Default)]
pub struct AuditLog {
    records: Vec<AuditRecord>,
    seq: u64,
}

impl AuditLog {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn record(&mut self, op: &str, principal: &str, allowed: bool) {
        self.seq += 1;
        self.records.push(AuditRecord {
            seq: self.seq,
            op: op.to_string(),
            principal: principal.to_string(),
            allowed,
            epoch_secs: now_secs(),
        });
    }

    pub fn iter(&self) -> impl Iterator<Item = &AuditRecord> {
        self.records.iter()
    }

    pub fn len(&self) -> usize {
        self.records.len()
    }

    /// Retention trim (policy: 90 days).
    pub fn trim_older_than(&mut self, cutoff_secs: u64) {
        self.records.retain(|r| r.epoch_secs >= cutoff_secs);
    }
}

pub fn now_secs() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}
