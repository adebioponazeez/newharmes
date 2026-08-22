# ApexForge L12 Ultra — Anti-Gravity Terminus (7-Layer Grounded Mode)

**Status: L12 + production hardening** — v1/v2/v3 complete (143/143 tests),
plus production subsystems: durable SQLite job ledger with crash recovery,
**hard deadlines** (job + latency-class, live cancellation), authenticated +
rate-limited control plane (healthz/prometheus), a **real LLM backend**
(fail-closed), and container deployment (Dockerfile + compose). Production
eval: **26/27 checks, 0 failures** (the 1 skip is the Rust crate → CI).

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
./scripts/init-anti-gravity.sh          # scaffold + seed + validate (126 tests)
python3 scripts/factory-orchestrator.py --jobs jobs.json    # run a batch
python3 scripts/factory-orchestrator.py --meta --jobs jobs.json  # recursive (L7)
python3 scripts/factory-orchestrator.py --backend mcp --jobs jobs.json  # REAL MCP wire
python3 scripts/factory-orchestrator.py --judge rule --jobs jobs.json   # external judge gate
python3 scripts/factory-orchestrator.py --serve --port 8765  # Terminus control plane
python3 scripts/factory-orchestrator.py --topology swarm     # topology simulation
python3 scripts/scale-run.py --jobs 120 --workspaces 4 --concurrency 12  # L12 scale
python3 scripts/eval-production.py --full    # production-grade eval (real-time)
python3 scripts/scaling_model.py --scenario fifty-org   # executable scaling math
python3 scripts/scaling_model.py --scenario trillion    # why trillion-fold is bounded
cat research/validation-logs/run-*.json  # evidence: protocol hash + KPIs
```

**Full PR automation (GitHub-native):** label any issue `factory` (or
`factory-dry` for branch-only) — `.github/workflows/issue-to-pr.yml` runs the
factory, opens a PR, and comments the job report. Idempotent per issue via the
durable store; concurrency-grouped; opt-in only.

**Production mode (durable + secured):**
```bash
export AG_CONTROL_TOKEN=$(openssl rand -hex 32)   # control-plane auth
export AG_DB_PATH=workspaces/jobs.db              # durable job ledger (SQLite WAL)
python3 scripts/factory-orchestrator.py --serve --port 8765   # authN'd control plane
docker compose up -d --build                      # or containerised
```

Docs: `docs/DEPLOYMENT.md` (runbook), `.env.example` (config), `Dockerfile`,
`docker-compose.yml`.

No `pip install` needed — the test runner is stdlib (`python3 tests/run_all.py`).
`pytest` works too if you have it.

**Terminus control plane (human review):** every `--meta` run writes evolution
candidates to `workspaces/terminus-bridge/evolution-ledger.json`. `--serve`
opens a dashboard where a human approve/reject button decides each candidate
(NFR-GOV-01): nothing is activated without it.

- `GET /` — dashboard of pending candidates
- `POST /api/evolution/<id>/review` — `{"approve": true, "reviewer": "...", "notes": "..."}`
- `GET /.well-known/agent-card` — A2A discovery (protocolVersion 0.3.0)
- `GET /agents/<role>` — single AgentCard per role

## What's inside

```
anti-gravity-root/
├── kernel/                  L1  Rust kernel crate (std-only, cargo test in CI)
│   ├── policy.json              <- SINGLE SOURCE OF TRUTH (Rust + Python parse it)
│   └── src/{policy,capability,boot}.rs + core/{agent_scheduler,alignment,audit}.rs
├── engine/                  Python reference engine + KnowledgeStore (L7, KSI-style)
│   ├── jobstore.py     durable SQLite job ledger (WAL, crash recovery, event log)
│   └── config.py       fail-fast production config (AG_* env, secrets from env)
├── protocols/
│   ├── base/                L3  MCP-shaped JSON-RPC + A2A-shaped AgentCard/Task
│   ├── meta/                L4  contract registry + distill/replay + evolution gate
│   ├── orchestration/       L5+ topology engine (supervisor/hierarchical/swarm/pipeline/consensus)
│   └── verification/        declarative pre/post conditions (no eval)
├── factories/
│   ├── codegen/             L5/6  SoftwareFactory + DryRunBackend + McpFactoryBackend
│   │                              + LLMFactoryBackend (real model, fail-closed)
│   ├── agent_factory/       L6  role specs -> kernel-minted agent teams
│   └── meta_factory/        L7  MetaFactory + TerminusBridge + TerminusControl
│                                    (human-review dashboard, authN, healthz,
│                                     prometheus, rate limit; stdlib)
├── protocols/
│   ├── base/mcp_stdio.py    L3  real MCP stdio transport (JSON-RPC 2.0, stdlib-only)
│   ├── meta/registry.py     L4  persistent evolution ledger (blueprint-carrying)
│   └── verification/        judges (+RuleJudge, +OpenAICompatibleJudge fail-closed)
├── engine/vectors.py        deterministic hashing vectorizer (vector-search seam)
├── observability/           traces (redaction) + metrics (p50/p95/p99)
├── scripts/                 init, orchestrator (--meta/--topology/--backend/--judge/--serve),
│                            scale-run, bench, demo_mcp_server
├── tests/                   126 tests, stdlib runner, failure injection
├── docs/                    GROUNDING-REPORT, NFR-SPEC, KPI-DASHBOARD, ARCHITECTURE
└── research/                star-data.json (GitHub REST snapshot) + run/scale logs
```

## Layers → verification mapping

| Layer | Implementation | Proven by |
|---|---|---|
| L1 Kernel | Rust crate + `engine/kernel.py` | `test_policy_kernel.py` (12 tests), `cargo test` in CI |
| L2 Runtime | workspace confinement + budget caps | `test_path_traversal_blocked`, `test_budget_breach_…` |
| L3 Protocols | `protocols/base/mcp_a2a.py` | `test_protocols.py` (schema validation) |
| L4 Meta | `protocols/meta/meta_protocol.py` | `test_meta_protocol.py` (deterministic distill + replay) |
| L5 Factory | `factories/codegen/software_factory.py` | `test_factory.py` (12 tests incl. injection) |
| L5+ Topologies | `protocols/orchestration/topologies.py` | `test_topologies.py` (10 tests: quorum, fail-stop, budget) |
| L6 Plug seam | `FactoryBackend` ABC + `AgentFactory` | swap DryRunBackend → live backend, zero orchestration changes |
| L4+ Evolution | `protocols/meta/evolution.py` | `test_evolution.py` (10 tests: gate, no silent mutation) |
| L7 Knowledge | `engine/knowledge.py` | `test_knowledge.py` (5 tests: dedup/rank/prune/persist) |
| L7 Terminus | blueprint export/import + conflicts | `test_export_import_roundtrip`, `test_bridge_conflict_detected_and_resolved` |
| L7 Meta-Factory | bounded recursive factories | `test_meta_factory.py` (depth/fanout/cycle/isolation) |
| L3 MCP transport | `protocols/base/mcp_stdio.py` + `scripts/demo_mcp_server.py` | `test_mcp.py`: end-to-end factory **over real MCP stdio** (init/tools/call), retries, meta-factory |
| Verification judges | `protocols/verification/judges.py` + `http_judge.py` | `test_judges.py`, `test_http_judge.py`: consensus, JSD drift, Goodhart, fail-closed HTTP judge |
| Vector search | `engine/vectors.py` | `test_vectors.py`: deterministic ranking, fallback |
| Evolution registry + control plane | `protocols/meta/registry.py`, `factories/meta_factory/terminus_http.py` | `test_registry_http.py`: persistence, HTTP review, A2A discovery, real-socket smoke |
| Production hardening | `engine/jobstore.py`, `engine/config.py`, `factories/codegen/llm_agent.py`, `Dockerfile` | `test_production_hardening.py` (8), `test_llm_backend.py` (5), `test_deployment.py` (4) |
| L12 Scale | `scripts/scale-run.py` | measured ~800 jobs/s, 0 denied, 20/20 topologies |

## Non-functional requirements & KPIs

- `docs/NFR-SPEC.md` — measurable NFRs (security, reliability, performance,
  observability, testability, maintainability, portability, governance, cost),
  each with a gate test.
- `docs/KPI-DASHBOARD.md` — instrumented KPIs with **real measured baselines**
  (scale harness ~800 jobs/s, 126/126 tests, 0 denied syscalls across 720
  dispatches, 5/5 topologies, 4/4 Terminus syncs).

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

## Roadmap (multiplication path) — all shipped

- **v1 ✅** kernel + contracts + single-factory job
- **v2 ✅** gated meta-protocol evolution + shared knowledge layer + Terminus
  multi-workspace sync (conflict-aware)
- **v3 ✅** bounded recursive meta-factory (factories spawning factories) +
  topology engine + measured scale harness
- **Production hooks ✅** real MCP stdio transport, external judges
  (rule + OpenAI-compatible, fail-closed), persistent human-review control
  plane, A2A discovery over HTTP
- **Next (continuous):** wire the HTTP judge to a real model endpoint
  (`AG_JUDGE_BASE_URL`), put the control plane behind auth/reverse proxy,
  swap the vectorizer for production embeddings.

## License

MIT — see repository root `LICENSE`.
