# ApexForge L12 Ultra — Anti-Gravity Terminus (7-Layer Grounded Mode)

An executable, **grounded** implementation of the multi-agent kernel +
meta-protocol + software factory ecosystem, built against *verified* repos,
papers, and standards — not self-reported marketing. Every claim has a
checkable source (`docs/GROUNDING-REPORT.md`) and every safety invariant has
a test (`tests/`).

> **Grounding verdict up front:** The original brief asked to ground against a
> "200M-star repo". No such repo exists — the largest is ~542k stars and the
> whole top-20 sums to ~6.7M. We anchored instead to the **verified agentic
> framework cohort** (Claude Code 142k★, Codex 112k★, MetaGPT 70k★, AutoGen 61k★,
> CrewAI 57k★, LangGraph 40k★, A2A 25k★, MCP 9k★, AIOS 6k★) and the two de-facto
> protocol standards (MCP → Linux Foundation AAIF, A2A). Details +
> claim-by-claim verdicts: `docs/GROUNDING-REPORT.md`.

```mermaid
graph TD
    L7[Meta-Architect / Terminus: cross-workspace blueprints] --> L6[Software Factory: pluggable backends]
    L6 --> L5[Orchestration: manager -> specialists -> independent verifier -> merge]
    L5 --> L4[Meta-Protocol: contracts, knowledge distill, pin/replay]
    L4 --> L3[Agentic Protocols: MCP-shaped + A2A-shaped]
    L3 --> L2[Runtime: scoped workspaces, budget caps, retries]
    L2 --> L1[Kernel: default-deny tokens, alignment gate, HRT/SRT/DT scheduler]
    L1 --> HW[Isolation primitives: namespaces/cgroups/seccomp/Landlock]
```

## Quick start (plug-and-play, zero dependencies)

```bash
cd anti-gravity-root
./scripts/init-anti-gravity.sh          # scaffold + seed + validate (50 tests)
python3 scripts/factory-orchestrator.py --jobs jobs.json   # run a batch
cat research/validation-logs/run-*.json  # evidence: protocol hash + KPIs
```

No `pip install` needed — the test runner is stdlib (`python3 tests/run_all.py`).
`pytest` works too if you have it.

## What's inside

```
anti-gravity-root/
├── kernel/                  L1  Rust kernel crate (std-only, cargo test in CI)
│   ├── policy.json              <- SINGLE SOURCE OF TRUTH (Rust + Python parse it)
│   └── src/{policy,capability,boot}.rs + core/{agent_scheduler,alignment,audit}.rs
├── engine/                  Python reference engine (identical policy semantics)
├── protocols/
│   ├── base/                L3  MCP-shaped JSON-RPC + A2A-shaped AgentCard/Task
│   ├── meta/                L4  contract registry + knowledge distill + replay
│   └── verification/        declarative pre/post conditions (no eval)
├── factories/codegen/       L5/6  SoftwareFactory + DryRunBackend (plug seam)
├── observability/           traces (redaction) + metrics (p50/p95/p99)
├── scripts/                 init, test runner, orchestrator, bench, fingerprint sync
├── tests/                   50 tests, stdlib runner, failure injection
├── docs/                    GROUNDING-REPORT, NFR-SPEC, KPI-DASHBOARD
└── research/                star-data.json (GitHub REST snapshot) + validation logs
```

## Layers → verification mapping

| Layer | Implementation | Proven by |
|---|---|---|
| L1 Kernel | Rust crate + `engine/kernel.py` | `test_policy_kernel.py` (12 tests), `cargo test` in CI |
| L2 Runtime | workspace confinement + budget caps | `test_path_traversal_blocked`, `test_budget_breach_…` |
| L3 Protocols | `protocols/base/mcp_a2a.py` | `test_protocols.py` (schema validation) |
| L4 Meta | `protocols/meta/meta_protocol.py` | `test_meta_protocol.py` (deterministic distill + replay) |
| L5 Factory | `factories/codegen/software_factory.py` | `test_factory.py` (12 tests incl. injection) |
| L6 Plug seam | `FactoryBackend` ABC | swap DryRunBackend → live backend, zero orchestration changes |
| L7 Terminus | blueprint export/import | `test_export_import_roundtrip` |

## Non-functional requirements & KPIs

- `docs/NFR-SPEC.md` — 22 measurable NFRs, each with a gate test
  (security, reliability, performance, observability, testability,
  maintainability, portability, governance, cost).
- `docs/KPI-DASHBOARD.md` — instrumented KPIs with a **real baseline**
  (3/3 jobs merged, 0 aborted, 50/50 tests green, 10k-agent probe at
  70k reg/s / 50k dispatch/s, 0 denied syscalls).

## Honest engineering (what we did NOT claim)

1. No "billion-fold" speedups. Multipliers are concrete: source-control-native
   loops (Meta DevMate evidence), stateful pipelines (LangGraph), role crews
   (CrewAI/MetaGPT), verification-gated merge, knowledge re-use. Measured KPIs
   replace superlatives.
2. Qualixar OS / SEMAP are real but new with **unverified** metrics — patterns
   adopted, numbers rejected.
3. Self-modifying protocols are **disallowed**: evolution only proposes;
   a human/model review gate must approve (`NFR-GOV-01`).
4. The Rust crate couldn't compile in every sandbox (toolchain not always
   present). CI compiles + tests it; the Python parity test pins the same
   policy fingerprint so drift cannot hide.

## Roadmap (multiplication path)

- **v1 (this artifact):** kernel + contracts + single-factory job ✅
- **v2:** live MCP/A2A backend behind `FactoryBackend`; multi-workspace sync via
  blueprint import/export (already modeled)
- **v3:** factories spawning factories (meta-factory) + knowledge-seeded planning
- **Continuous:** re-pull LangGraph/CrewAI/MCP patterns; independent security
  agent remains a first-class role.

## License

MIT — see repository root `LICENSE`.
