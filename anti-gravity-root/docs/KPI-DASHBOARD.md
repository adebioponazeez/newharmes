# Key Performance Indicators (KPI) Dashboard
Key indicators are instrumented (`observability/metrics.py`, `factory
orchestrator`) and recorded in `research/validation-logs/run-*.json`.

## KPI registry

| ID | Indicator | Definition / formula | Target | Instrumentation |
|---|---|---|---|---|
| KPI-01 | Job throughput | `counter:factory.jobs.started` per window | ≥ 1,000 jobs/hr at 6-way parallelism (scale test) | factory metrics |
| KPI-02 | Merge rate | merged / started | ≥ 90% on clean issues | `counter:factory.jobs.merged` |
| KPI-03 | Verification pass rate | merged / started where verifier found zero defects | ≥ 80% (residual defects should be rare) | verification checks |
| KPI-04 | False-merge rate | merged jobs later reverted | 0 tolerated | CI integration |
| KPI-05 | Kernel latency P50/P95 | `histogram:kernel.latency_ms{latency_class=…}` | P50 < 5ms, P95 < 20ms (eng ref); Rust p95 < 100µs | kernel metrics |
| KPI-06 | SLA miss rate | `counter:kernel.latency.sla_miss` / dispatches | 0% | kernel metrics |
| KPI-07 | Budget adherence | jobs with `budget_breached=false` / started | 100% (breach ⇒ abort, so effectively enforced) | `test_budget_breach_…` |
| KPI-08 | Denied-syscall rate | `counter:kernel.syscalls.denied` | ≤ 1% of syscalls; every denial audited | kernel metrics |
| KPI-09 | Cost per job | Σ cost_usd per job across roles | documented per backend; tracked in `JobReport.budget` | job report |
| KPI-10 | Tokens per merged job | Σ tokens across roles | ≤ role budget sum; tracked | job report |
| KPI-11 | Retry rate | `factory.retry` events / dispatches | < 5% (transient only) | tracer |
| KPI-12 | Audit coverage | decisions with audit record / total decisions | 100% | kernel audit + tests |
| KPI-13 | Trace completeness | jobs with start+end+all specialist traces | 100% | `test_job_runs_through_kernel_gate_audit` |
| KPI-14 | Protocol replay fidelity | export→import hash equality | 100% | `test_export_import_roundtrip` |
| KPI-15 | Test pass rate | suite: passed / total | 100% (currently **50/50**) | tests/run_all.py |
| KPI-16 | Coverage of security gates | NFR-SEC tests / all NFR-SEC | 100% | test suite |
| KPI-17 | Judge gate rate | jobs where judge approved / started | documented; judges are advisory to verifier verdict | `factory.judge.approved/rejected` metrics |
| KPI-18 | MCP round-trip integrity | factory jobs completed over real MCP transport / attempted | 100% | `test_mcp.py` + orchestrator `--backend mcp` |
| KPI-19 | Human review coverage | evolution decisions made / candidates proposed | trend up to 100%; dashboard enables it | `TerminusControl` + `evolution-ledger.json` |
| KPI-20 | Judge fail-closed rate | approved=false on judge outage / judge invocations | 100% | `test_http_judge_fail_closed_on_*` |
| KPI-21 | Control-plane availability | dashboard/API respond in smoke test + real-socket E2E | 100% | `test_full_http_smoke_via_real_socket` |

## Baseline from an actual run (this repository, 2026-08-22)

Source: `research/validation-logs/run-20260822T092900Z.json`

```
jobs.started = 3
jobs.merged = 3
jobs.aborted = 0
jobs.verification_failed = 0
kernel.syscalls.denied = 0
protocol_hash = fcd8c617138add0d
```

Kernel scale probe (`python3 scripts/bench-kernel.py`, 10,000 agents, same
machine, 2026-08-22):

```
registrations: 10000 @ 70,475 reg/s
dispatches:    10000 @ 50,206/s
latency:       p50 < 1ms  p95 < 1ms (Python reference engine)
denied:        0 / 10,000
```

Rust kernel targets p95 < 100µs — measured in CI (`cargo test --release` +
bench job) once the toolchain runs there.

## L12 baseline — scale harness (measured 2026-08-22)

Source: `research/validation-logs/scale-*.json` (reproduce: `python3 scripts/scale-run.py
--jobs 120 --workspaces 4 --concurrency 12 --ms 0.5`)

| Indicator | Value |
|---|---|
| Jobs | 120 started → **120 merged**, 0 aborted (100% merge on clean issues) |
| Throughput | **806.3 jobs/s** across 4 isolated workspaces @ concurrency 12 |
| Denied syscalls | **0 / 720** dispatches — default-deny held at scale |
| Terminus sync | 4/4 publish→pull round-trips verified, **0 conflicts** |
| Topologies | supervisor/hierarchical/swarm/pipeline/consensus: **20/20 runs passed**, 100 kernel-gated executions |
| Evolution gate | pending candidates only promote via explicit approve (10/10 gate tests) |
| Recursion | depth cap + fanout cap + cycle detection exercised (6/6 meta-factory tests) |
| Tests | **126/126 green** (was 50/50 at v1, 87/87 at L12, 109/109 with MCP+judges+vectors) |
| MCP production hook | full factory + recursive meta-factory ran over **real MCP stdio** (3/3 merged, 0 denied) |
| Control plane | live preview served; 3 candidates proposed → 1 activated via **human HTTP review**; A2A card served (0.3.0) |

## Production-grade evaluation (real-time, 2026-08-22)

Source: `research/validation-logs/prod-eval-20260822T123207Z.json` (+ `.md`),
reproduce: `python3 scripts/eval-production.py --full`.

**Score: 26/27 checks PASS (0 failures)** — 5 new production-hardening gates:

| Gate | Result |
|---|---|
| prod.durable | SQLite ledger: merged job with full per-role task log; stale-`running` job recovered as orphaned and resumable |
| prod.deadline | runaway job cancelled at job_wall_ms → `aborted` with deadline error |
| prod.auth | healthz + prometheus open; `/api/*` 401 without token, 200 with; 4th request from one IP → 429 |
| prod.llm_backend | real OpenAI-compatible adapter ran a full factory job with artifacts; schema/transport failures fail-closed |
| prod.deploy | Dockerfile (multi-stage Rust + Python, HEALTHCHECK /healthz), compose with token env, .env.example |

Hardening added this pass: deterministic denylist matrix (6 roles × 17 ops),
budget + latency + job deadlines enforced live, 143/143 tests.

| Category | Result |
|---|---|
| ENV / static health | python 3.11, 19 modules import, Rust/Python policy fingerprint **identical** |
| Test suite | **126/126 passed** (0 failed) |
| Security | 6 roles × 17 ops default-deny matrix **0 violations**; expired/revoked/deny-list rejected; traversal aborted; budget breach terminal; **0 secret leaks** |
| Reliability | Clean soak **200/200 merged**, 0 denied, idempotent. Chaos soak (10% transient + 5% verify fail): 190 merged / 10 verification_failed, 16 retries, **started == terminal**, traces complete |
| Performance | kernel **70,244 reg/s**, **52,263 dispatch/s**, p50/p95 < 1ms, 0 denied |
| Scale | **838.8 jobs/s** across 4 workspaces @ concurrency 16; 200/200 merged; 0 denied; 5/5 topologies; 4/4 sync |
| Interop | Real MCP stdio: handshake + 3 tools + full factory job merged (avg **0.45ms** RTT). Real HTTP control plane: dashboard 1.8ms, state 1.1ms, A2A 1.1ms, review 1.4ms; SIGTERM → **exit 0** |
| Governance | approve→apply, reject blocked, restart-safe; depth cap + cycle containment; Terminus conflict→block→resolve |
| Observability | 2/2 jobs, 8/8 specialists traced; 8/8 syscalls audited; **0 missing trace IDs** |
| External | live GitHub star refresh (langgraph 40,223★ verified) |

**Score: 21/21 executable checks PASS (100%)** — the only SKIP is the Rust
 crate (`cargo` not in this sandbox; `cargo test + clippy + parity` run in CI).

## Honest indicator limits

- These are **system** KPIs. Model-quality KPIs (defect rate of generated code
  in production, human-review acceptance) require a live backend and a real
  codebase — the plug seam is `FactoryBackend`.
- Star counts are intentionally **excluded** as KPIs: popularity ≠ quality
  (see `docs/GROUNDING-REPORT.md` §4).
