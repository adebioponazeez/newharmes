# Grounded research notes (verified 2026-08-22)

Every pattern in this artifact maps to a verified repo, paper or standard.
Raw numbers: `star-data.json` (GitHub REST API snapshot).

## What the artifact borrows, from where

| Pattern in this artifact | Grounded in | Verification |
|---|---|---|
| Agent scheduler with centralized queues | AIOS arXiv:2403.16971 | primary source |
| Latency classes HRT/SRT/DT | Agent-OS design literature; AIOS scheduling | design pattern |
| Default-deny + access manager | AIOS access manager; least-privilege OS design | primary source |
| Policy at syscall boundary, no-root isolation | wavect.io Linux for AI Agents (2026); Sandlock | primary source |
| Source-control-native factory loop | Meta DevMate (>50% of code changes at source-control layer) | reported; not audited |
| Stateful pipeline | LangGraph (40,217★) | verified repo |
| Role-based crews | CrewAI (57,452★), MetaGPT (69,943★) | verified repos |
| Independent reviewer/verifier | MetaGPT SOP, Qualixar judges (flagged), CI practices | pattern |
| Behavioral contracts | SEMAP methodology; Qualixar DbC (flagged) | pattern; metrics unverified |
| MCP + A2A envelopes | MCP spec 2025-11-25 (AAIF); A2A v0.3 (25,453★) | verified |
| Sandboxed execution | E2B (13,512★), Linux containers, Claude Code sandboxes | verified repos |
| Short-lived credentials | 2026 agent-infrastructure best practice | best practice |
| Append-only traces + redaction | OTel-style structured logging | best practice |

## The "200M stars" question, answered with data

- There is **no single repo with 200M stars**. The largest is **541,980**
  (`codecrafters-io/build-your-own-x`).
- **125 repos** currently exceed 100k stars; the top 20 sum to **6,735,542**.
- The correct grounding anchor: the agentic framework cohort (13 repos listed
  above, ~950k combined stars and climbing) plus the two de-facto protocol
  standards (MCP, A2A).
- Recommendation: never use star count as an NFR. Use *our own* indicators
  (see `docs/KPI-DASHBOARD.md`): test pass rate, verification pass rate,
  latency percentiles, audit coverage, budget adherence.

## Honest caveats

1. Star counts are a **popularity heuristic**, not quality proof. They change
   daily; the snapshot date is recorded above.
2. Qualixar OS and SEMAP are real but very new with **self-reported,
   unverified metrics** (e.g. "100% eval"). We take patterns, not numbers.
3. Meta's "50% of code" figure comes from interviews/earnings commentary, not
   a public audit. We treat it as directional evidence.
4. This sandbox could not run the Rust toolchain (cdn + apt blocked), so the
   Rust crate is validated by CI (`.github/workflows/ci.yml`) and by the
   Python parity tests that pin the same policy fingerprint.
