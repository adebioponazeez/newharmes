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

## Honest indicator limits

- These are **system** KPIs. Model-quality KPIs (defect rate of generated code
  in production, human-review acceptance) require a live backend and a real
  codebase — the plug seam is `FactoryBackend`.
- Star counts are intentionally **excluded** as KPIs: popularity ≠ quality
  (see `docs/GROUNDING-REPORT.md` §4).
