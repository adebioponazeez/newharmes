//! ApexForge L1: Multi-Agent Kernel Module (canonical Rust implementation).
//!
//! Grounded in:
//!   * AIOS (arXiv:2403.16971) -- agent scheduler, LLM kernel, access manager,
//!     centralized per-module queues;
//!   * Linux isolation primitives -- namespace/cgroup/seccomp/Landlock policy at
//!     the syscall boundary (wavect.io 2026 "Linux for AI Agents", Sandlock);
//!   * "You're writing an OS" agent-kernel patterns -- microkernel, least
//!     privilege, default-deny.
//!
//! Policy is a single source of truth in `kernel/policy.json`. This crate does
//! NOT depend on a JSON library; instead it pins `POLICY_FINGERPRINT`, which CI
//! (and the Python parity test) verify against the canonical file. Any drift is
//! a failed build, never a silent divergence.
//!
//! NOTE: the Rust toolchain is not available in every development sandbox; the
//! Python reference engine under `engine/` executes the identical semantics so
//! the ecosystem is always testable. Both are validated in CI.

pub mod boot;
pub mod capability;
pub mod core;
pub mod policy;
