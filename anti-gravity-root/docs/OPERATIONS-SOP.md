# How the autonomous system works — loops, graph, SOP, robustness

This is the plain-language architecture of ApexForge/anti-gravity-root, mapped
to the code that implements it. Every loop below is bounded; every route below
is explicit; every metric below is measured in `research/validation-logs/`.

## 1. The two loops (and the graph between them)

```
                    OUTER LOOP (event-driven, durable)
  ┌──────────────────────────────────────────────────────────────────────┐
  │  issue/event → queue → StateGraph.run() → artifacts → PR → review →  │
  │  merge → knowledge/evolution → (seeds the next run)                  │
  └───────────────▲──────────────────────────────────────────────────────┘
                  │
                  │  INNER LOOP (agent execution, bounded)
                  │  plan → specialist.do → verify → [retry ≤ max_retries]
                  │  └─ budget caps + latency caps + deadline (kernel)
                  └─── every inner iteration is a graph node transition
```

* **Inner loop** — `SoftwareFactory` + `KernelEngine`: an agent attempts an
  operation, the kernel grants/denies (default-deny), charges budget, enforces
  the latency class; failure is either `TransientError` (retry with 250/1000/
  4000ms backoff) or fatal (abort). Bounded by `max_retries`, role budgets,
  latency deadlines and the job wall deadline.
* **Outer loop** — `protocols/orchestration/graph.py::StateGraph`: an explicit
  DAG (`plan → architect → coder → tester → security → verify → merge|retry|
  reject`) with guard functions on every edge, a step budget (`max_steps`),
  a per-node repeat cap (`max_node_repeats`), and durable journaling into the
  JobStore (`graph.node`, `graph.end` events). A crash mid-graph leaves the
  events; the next run resumes after orphan recovery.
* **Meta loop** — bounded recursion in `MetaFactory` (depth ≤3, fanout ≤4,
  cycle detection) + `EvolutionRegistry` (human-approved protocol candidates)
  + knowledge curation (`KnowledgeStore`). Agents stay disposable; the
  knowledge base is the persistent object (KSI, arXiv:2607.19592).

## 2. Automation routes (seamless by construction)

| Route | Entry | Exit | Code |
|---|---|---|---|
| Issue → PR (GitHub-native) | label an issue `factory` / `factory-dry` | `.github/workflows/issue-to-pr.yml` runs `issue_bridge.py` → branch/commit/push + `gh pr create` + issue comment | `scripts/issue_bridge.py`, `.github/workflows/issue-to-pr.yml` |
| Issue → PR (self-hosted) | `scripts/pr_pipeline.py --jobs X` | branch + commit + `gh pr create` | `factories/codegen/*`, `scripts/pr_pipeline.py` |
| Issue → batch | `--jobs jobs.json` | `research/validation-logs/run-*.json` | orchestrator |
| Issue → recursive | `--meta --jobs jobs.json` | subtree of child factories + knowledge | `MetaFactory` |
| Issue → simulation | `--topology swarm` | TopologyRun verdict | `TopologyEngine` |
| Serve control plane | `--serve` | `/healthz`, `/metrics`, dashboard, A2A | `terminus_http.py` |
| Live model backend | `AG_LLM_BASE_URL` | structured-JSON agents (fail-closed) | `LLMFactoryBackend` |

Every route funnels through the SAME kernel gate, budget caps, and verifier —
there is no bypass path that a topology, backend, or script can take.

## 3. Standard SOP (interpreting "MTOT" as Mean Time to Output/Throughput)

| Metric | Definition | Measured (this machine, full eval) |
|---|---|---|
| **MTOT / MTTT** | mean time for one issue → merged output | factory histogram `factory.job.duration_ms` (p50/p95/p99); batch soak 200 jobs in ~0.7 s wall for 6 kernel-gated dispatches each |
| **MTTR** | mean time to recover a crashed job | `JobStore.recovery_latency_ms` = stale-heartbeat detection (default 60 s configuration; measured per recovery in `job.orphaned` event) |
| **MTTF / failure rate** | jobs failing per job | chaos soak: ~5–10% injected failures → every job terminates in `merged/verification_failed/aborted`; `raised=terminal` invariant holds |
| **PRT / throughput** | PRs (jobs) per second | dry-run 838 jobs/s (4 workspaces, concurrency 16); real PR ceiling = GitHub API rate limit (see PROD-READINESS.md) |
| **TA (trace age)** | time from event to trace | traces are synchronous: every decision is emitted before it resolves |

## 4. Robustness guarantees (what we can honestly claim)

| Guarantee | Mechanism | Test |
|---|---|---|
| Fail-closed | default-deny; judge outage ⇒ reject; LLM schema error ⇒ abort | `test_policy_kernel`, `test_http_judge_*`, `test_llm_backend` |
| Bounded resource use | budget caps, latency caps, deadline, recursion caps | `test_budget_breach_*`, `test_latency_class_hard_cancellation` |
| Crash-safe | SQLite WAL journal + orphan recovery + idempotent replay | `test_crash_recovery_from_stale_running_job` |
| No infinite loops | graph step budget + node repeat cap + cycle detection | `test_cycle_detection_caps_runaway_loop`, `test_step_budget_exceeded` |
| Independent verification | verifier role + optional judges (consensus) + drift/Goodhart monitors | `test_factory_*`, `test_judges` |
| No silent mutation | evolution needs explicit human approval | `test_evolution`, `test_registry_http` |
| Observable | every syscall audited + traced, Prometheus metrics, redaction | `test_observability`, `prod.auth` |

## 5. What we deliberately do NOT claim

* **Exactly-once** — we give idempotent re-execution + audit (at-least-once).
* **No human needed** — evolution requires a human; merges require verifier.
* **Billion/trillion-fold** — see PROD-READINESS.md for the math.
* **Model quality** — SWE-bench % is a property of the *model* (we don't ship
  one); the factory's job is to constrain, verify and scale whatever model is
  plugged in.
