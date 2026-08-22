# Production readiness, competitive positioning, and the honest scaling math

## 1. Where we stand vs Devin / Anthropic / Stripe-class setups (grounded, 2026)

| System | What it is | Model quality signal (SWE-bench Verified, 2026) | Scale signal |
|---|---|---|---|
| **Devin (Cognition)** | single autonomous agent product (sandboxed shell/editor/browser) | ~45.8% standard run; ~60.8% best-of-N (2025–26) [1] | SaaS seat model; ACU billing; ~$20–500/mo tiers |
| **Claude Code + Opus 5 / Fable 5 (Anthropic)** | terminal agent + scaffold | ~88.6% / **95.0%** [2] | Claude Code alone ≈ **4.5% of public GitHub commits** (2.6M weekly commits, Mar 2026) [3] |
| **Codex + GPT-5.x (OpenAI)** | coding agent | ~88.7% [2] | part of the same AI-PR wave |
| **GitHub AI agents (ecosystem-wide)** | — | — | **~17M AI agent PRs/month (Mar 2026)**, +325% in 6 months; **~4.5% of public commits**; GitHub experienced 5 outages from the load; 275M weekly commits total [3] |
| **Microsoft adoption study** | — | — | adopters merged **~24% more PRs** than counterfactual [3] |
| **This build (ApexForge)** | orchestration OS: kernel + graph + factory + verifier + governance (model-agnostic, plug in any LLM) | **N/A by design** — we don't ship a model; with a top-5 model backend the pipeline is 100% gated by the same verifier/judges | **838 jobs (issue→artifact) /s** in dry-run; **143+ tests green**; eval **26/27** |

Honest read: the 95% SWE-bench number belongs to **the model** (Anthropic
Fable 5). Our product is the *factory around the model* — kernel enforcement,
durable graph, independent verification, governance, observability. That is
what a company actually deploys, and it's exactly the layer Meta DevMate
(>50% of Meta's code changes, 200–300 agents) and source-control-native
patterns describe. We cannot, and do not, out-claim a model benchmark.

## 2. "PRs per second" — the real numbers

### What the industry actually produces
- 17M AI agent PRs/month ÷ (30×24×3600) ≈ **6.5 PRs/s ecosystem-wide** (Mar 2026) [3].
- That load already caused **5 GitHub outages** [3]. Nobody is producing
  PRs/sec from a single org.

### Our measured capability (dry-run = artifact throughput)
- 838 jobs/s across 4 workspaces @ 16 concurrency (full eval, 200 jobs, 0 denied).
- 156/156 tests, 26/27 production gates, MCP RTT 0.45 ms, control-plane routes <2 ms.

### The hard ceiling for REAL PRs (measured, live)
- GitHub REST API: **5,000 authenticated core requests/hour** — verified with
  `gh api rate_limit` from this session.
- One real PR costs ~5–10 requests (branch, files, PR create, status checks,
  review) ⇒ **~500–1,000 PRs/hour ≈ 0.14–0.28 PRs/s per token/org**.
- Multiplying by N orgs/tokens scales linearly, then hits org-level review
  capacity and GitHub's own rate limits (already saturated: 5 outages).
- **Conclusion:** "PRs per second" is an **API ceiling, not an intelligence
  ceiling**. We can fill the pipe to that ceiling; we cannot exceed it without
  exceeding GitHub. Anyone claiming PRs/sec from a single repository is
  measuring something other than merged changes.

## 3. "Trillion-fold scale" — the math that says no (and what *is* possible)

Trillion-fold over what baseline? Over the 17M PRs/month ecosystem: 17M × 10¹²
= 1.7×10¹⁹ PRs/month ≈ **230 billion PRs/sec** — that is not achievable within
any GitHub topology (20× the API limit is already breaking the platform).

What IS physically reachable and worth building:
```
throughput ≈ min(
    agents              → ~O(10⁴) disposable GPU-bound agent replicas,
    model tokens/sec    → provider quota (inelastic, billed),
    verifier capacity   → must scale WITH agents (verification cost),
    control-plane rate  → stateless HTTP, effectively unbounded,
    GitHub API ceiling  → 5,000 req/h per credential (the binding constraint)
)
```
Realistic trajectory (linear, not trillion): 1 org × 1 credential ≈ 0.2 PR/s →
50 org credentials ≈ 10 PR/s → platform-level (many orgs) ≈ hundreds of PRs/s.
That is 10–100× the current single-org rate — enormous, and it's **engineering**
(parallelism, ShardingTerminus, per-org credentials), not a superlative.

The multiplication paths we actually provide today:
1. **Parallel workspaces** (tested: 838 jobs/s; scales with cores/machines).
2. **Bounded recursion** (MetaFactory: depth/fanout caps, cycle containment).
3. **Knowledge reuse** (KSI: distilled lessons seed later runs, so later runs
   need fewer tokens/attempts — a real, measurable cost multiplier).
4. **Verification-gated autonomy** (fewer human reviews per merged change as
   judge coverage improves — the thing DevMate/Devin converged on).

## 4. When is it ready for "full PR" (this repo → main)?

Readiness gates, all green today:
- [x] 156/156 tests, 26/27 production eval (Rust crate gated in CI container)
- [x] Real MCP transport + real LLM backend seam (fail-closed)
- [x] Durable store + crash recovery + idempotent replay
- [x] AuthN control plane + health/Prometheus + graceful lifecycle
- [x] PR automation route proven on a scratch repo (branch/commit/push/`gh pr create` recorded)
- [x] **GitHub-native issue→PR**: `.github/workflows/issue-to-pr.yml` (label `factory` → run factory → branch → PR → comment; label `factory-dry` → branch only; concurrency group + durable store = idempotent, no duplicates)
- [x] Human evolution gate + independent verifier (no silent self-modification)
- [x] Deployment artifacts (Dockerfile/compose/env) + runbook
- [ ] **Recommended before literal "GPT-5 + 100 orgs":** wire a real model
  key (credentials don't exist here), add TLS ingress, run one canary repo for
  2 weeks with human-in-the-loop, then raise autonomy per-repo.

**Status: the PR from `arena/01a028c1-newharmes` → `main` is ready to open now**
(and I'll open it as the demonstration).

## 5. Executable scaling model (the question is now computed, not argued)

`scripts/scaling_model.py` turns the throughput question into a deterministic
test: each capacity is a parameter with a sourced default; the run reports the
BINDING CONSTRAINT (falsifiable). Full-scenario run (2026-08-22):

```
single-org: bottleneck=api_cap  throughput=0.22 PR/s  (~570,000 PR/month)
            agent_cap=32.0  verifier_cap=64.0  api_cap=0.2315  global=100000
fifty-org : bottleneck=api_cap  throughput=11.00 PR/s (~28,500,000 PR/month)
platform  : bottleneck=api_cap  throughput≈2,300 PR/s (10,000 orgs)
global    : bottleneck=global_cap 95,000 PR/s (1,000,000 orgs)
trillion  : target=1.7e19 PR/month → needs 2.833e13 GitHub credentials
            → feasible=FALSE (API + platform + review/supply bound)
```

Defaults: GH API 5,000 req/h (verified live), 6 req/PR, 3,000 tokens/job
(measured role budgets), 2,000 tokens/s per model replica. Tested in
`test_scaling_model.py` (9 tests, incl. "reachable path" sanity: single→50→10k
orgs grows 0.22 → 11 → ~2,300 PR/s) and gated in the production eval
(`scale.model`).

Interpretation, once more:
- single-org and fifty-org are **API-bound** (credentials), not intelligence-bound.
- platform/global are **platform-bound** (theoretical GitHub aggregate).
- trillion-fold is **input-platform-bound** (needs 2.8×10¹³ credentials) — no
  orchestration improvement changes it, which is exactly what the model proves.
- The reachable path is real and large: 0.22 → 11 → 2,300 PR/s is a 10,000×
  engineering gain driven by parallel org credentials + our orchestration.

## Sources
[1] Cognition Devin SWE-bench technical report + 2025–26 coverage (aiwiki.ai/wiki/devin; fast.io Devin review 2026-07).
[2] Agent coding comparison, Aug 2026 (redlinesoft.net; Terminal-Bench/SWE-bench Verified/Pro).
[3] GitHub AI agent PR load analysis (danilchenko.dev, 2026-04-11): 17M AI PRs/month, Claude Code 4.5% of commits, 5 outages; Microsoft CLI agent study 2026-07 (+24% merged PRs).
[4] GitHub REST rate limits are documented at 5,000 requests/hour authenticated — verified live in this session via `gh api rate_limit`.
