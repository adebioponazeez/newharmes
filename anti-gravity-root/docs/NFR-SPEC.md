# Non-Functional Requirements (NFR) Specification
Each requirement has an ID, a measurable acceptance criterion, and the test
that proves it. An NFR without a gate is a wish; these are gates.

| ID | Category | Requirement | Measurable acceptance criterion | Proof |
|---|---|---|---|---|
| NFR-SEC-01 | Security | Default-deny policy at every capability boundary | An operation not granted to a role is rejected **before** execution, with `denied` audit record | `test_default_deny_rejects_ungranted_role`, `test_least_privilege_denied` |
| NFR-SEC-02 | Security | Blanket deny-list cannot be overridden by grants | `secrets.read`, `network.external`, `shell.unsandboxed` always rejected | `test_blanket_deny_wins_even_with_grant`, `test_unknown_syscall_denied` |
| NFR-SEC-03 | Security | Short-lived capability tokens (least privilege) | TTL = 900s from policy; expired tokens rejected; revocation immediate | `test_register_issues_ttl_token`, `test_expired_token_rejected_at_syscall`, `test_revoked_token_rejected` |
| NFR-SEC-04 | Security | Workspace confinement | Path escaping the job workspace is rejected; file never created | `test_path_traversal_blocked` |
| NFR-SEC-05 | Security | Secrets never in logs | Keys matching redaction list become `***REDACTED***` recursively | `test_secrets_redacted_from_traces` |
| NFR-REL-01 | Reliability | Idempotent jobs | Same job_id returns the same report; no duplicate workspaces | `test_idempotent_job_same_report_same_workspace` |
| NFR-REL-02 | Reliability | Transient failures retried with capped backoff | ≤3 retries, 250/1000/4000ms; success after failure | `test_transient_failure_retried_then_merges`, `test_persistent_failure_aborts` |
| NFR-REL-03 | Reliability | Budget breach is terminal, never retried | Abort in ≤1 dispatch; zero retries logged | `test_budget_breach_aborts_and_never_retries` |
| NFR-REL-04 | Reliability | Independent verification before merge | Implementer cannot mark its own work merged; verdict comes from `verifier` | `test_independent_verification_blocks_merge`, `test_verifier_role_is_distinct_from_implementers` |
| NFR-PERF-01 | Performance | Kernel dispatch overhead bounded | Python reference tracks latency histogram; Rust target p95 < 100µs (CI benchmark, see KPI dashboard) | `test_latency_sla_miss_recorded`, `histogram:kernel.latency_ms` |
| NFR-SCALE-01 | Scalability | Registry/scheduler scale with N agents | 10k registrations + schedule under stress script; no global lock in dispatch path (queues per class) | `scripts/bench-kernel.py` (CI job) |
| NFR-OBS-01 | Observability | Every decision traced end-to-end | kernel.register/syscall/schedule.end + factory job.start/end events present; trace_id on every event | `test_job_runs_through_kernel_gate_audit` |
| NFR-OBS-02 | Observability | Audit trail append-only | Denied AND allowed decisions recorded in order | `test_audit_trail_is_append_only` |
| NFR-OBS-03 | Observability | KPI metrics available | counters + gauges + p50/p95/p99 histograms in snapshot | `test_metrics_record_full_pipeline`, `test_histogram_percentiles` |
| NFR-TEST-01 | Testability | Zero-dependency test suite | `python3 tests/run_all.py` on bare Python 3.9+ (no pip install) | CI step (stdlib runner) |
| NFR-TEST-02 | Testability | Deterministic tests, no network | all tests offline; injected failures are explicit | entire suite |
| NFR-MAIN-01 | Maintainability | Single source of truth for policy | `kernel/policy.json` parsed by Rust + Python; fingerprint parity enforced | `test_rust_python_policy_parity_contract`, `scripts/sync-policy-fingerprint.py`, CI drift check |
| NFR-MAIN-02 | Maintainability | Versioned protocol replay | blueprints round-trip hash-identical | `test_export_import_roundtrip`, `test_distill_is_deterministic_and_pins_content` |
| NFR-PORT-01 | Portability | Core runtime optional deps | Python engine: stdlib only. Rust kernel: std only. | `Cargo.toml` (empty `[dependencies]`), imports in `engine/` |
| NFR-GOV-01 | Governance | Self-modification requires a gate | Meta-protocol `evolve()` only proposes; `import_blueprint()` is explicit; no silent mutation | `test_contract_role_mismatch_rejected`, design doc |
| NFR-COST-01 | Cost | Hard budget caps per role | Tokens/USD/wall caps from policy; breach aborts job | `test_budget_breach_is_permanent` |
| NFR-COMP-01 | Interop | MCP/A2A-shaped message contract | Envelopes validated; spec revisions pinned | `test_protocols.py` |
| NFR-PROF-01 | Analytics | Job-level KPI attribution | Every JobReport carries trace_id + protocol hash + budget snapshot | `JobReport.to_dict()`; `job-report.json` in workspaces |
| NFR-GOV-02 | Governance | Recursion depth bounded | Subtasks deeper than max_depth are recorded as `depth_capped`, never spawned | `test_depth_cap_prevents_unbounded_recursion` |
| NFR-GOV-03 | Governance | Fanout bounded | No more than max_fanout (4) children per run | `test_recursive_factory_merges_with_children` |
| NFR-GOV-04 | Governance | Cycle detection | An issue appearing in its own ancestry is recorded as error; no infinite loop | `test_cycle_detection_records_error_not_infinite_loop` |
| NFR-REL-05 | Reliability | Evolution requires explicit review | Candidates stay pending without a reviewer; only approval activates | `test_evolution_never_mutates_protocol_itself`, `test_approve_promotes_to_active` |
| NFR-OBS-04 | Observability | Terminus sync ledger & conflict control | Divergent publishes → `conflict`; pull blocked until reviewed resolution; ledger persists | `test_bridge_conflict_detected_and_resolved`, `test_bridge_ledger_persists_across_instances` |
| NFR-SCALE-02 | Scalability | Multi-workspace throughput with isolation | N jobs across M workspaces at concurrency C, 0 denied, 100% merge on clean issues | `scripts/scale-run.py` (measured 806 jobs/s) |
| NFR-MAIN-03 | Maintainability | Knowledge integrity | Dedup by (source,text); deterministic ranking; prune keeps highest value; export/import byte-stable | `test_knowledge.py` (5 tests) |
| NFR-SEC-06 | Security | No agent outside the kernel | AgentFactory mints teams only through kernel.register; unknown roles rejected before minting | `test_agent_factory_rejects_unknown_role_and_blank_name` |
| NFR-TOP-01 | Reliability | Topology verdicts are kernel-gated | Every node routes through `kernel.schedule_async`; quorum/consensus rules enforced; budget breach propagates as failure | `test_topologies.py` (10 tests) |
| NFR-COMP-02 | Interop | Real MCP transport (production hook) | SoftwareFactory runs a full job via MCP stdio `initialize`/`tools/list`/`tools/call` over a subprocess; spec revision pinned | `test_mcp.py` (6 tests incl. transient retry + recursive meta-factory) |
| NFR-REL-06 | Reliability | External judge can veto merge | Judge (`consensus_judge` or any callable) verdict ANDs with verifier; rejection => `verification_failed` with votes+reasons recorded | `test_factory_external_judge_blocks_merge`, `test_factory_consensus_judge_hook` |
| NFR-OBS-05 | Observability | Distributional drift + Goodhart signals visible | JSD-based drift monitor and success-jump-without-evidence detector return structured warnings; judge reasons auditable | `test_drift_monitor_warmup_then_detection`, `test_goodhart_detector_flags_jump_without_knowledge` |
| NFR-MAIN-04 | Maintainability | Vector-search seam without ML lock-in | Deterministic hashing vectorizer (stdlib) with cosine ranking; swappable embedder; keyword fallback | `test_vectors.py` (5 tests) |
| NFR-GOV-05 | Governance | Human review survives restarts | Evolution candidates persist (blueprint included) to a JSON ledger; approve/reject via HTTP UI; only `approved` can be applied | `test_register_persists_across_instances_and_carries_blueprint`, `test_review_via_http_route` |
| NFR-COMP-03 | Interop | A2A discovery over HTTP | `GET /.well-known/agent-card` + `GET /agents/<role>` serve protocolVersion 0.3.0 cards | `test_a2a_discovery_endpoints`, `test_full_http_smoke_via_real_socket` |
| NFR-OBS-06 | Observability | External judge fail-closed | Any transport/parse failure => approved=False with structured reason; no silent pass on judge outage | `test_http_judge_fail_closed_on_transport_error`, `test_http_judge_fail_closed_on_bad_shape` |
| NFR-PERF-02 | Performance | Control plane overhead bounded | Dashboard/API respond <100ms on localhost; body cap 64KB; no external assets | smoke test + `test_full_http_smoke_via_real_socket` |

## Risk register (things we knowingly did NOT claim)

| Risk | Mitigation |
|---|---|
| Rust kernel unbuilt in some sandboxes | CI compiles+tests on every push; Python reference mirrors semantics; parity test pins fingerprint |
| Star counts fluctuate | snapshot date recorded; never used as an acceptance criterion |
| Qualixar/SEMAP metrics unverified | patterns only; metrics excluded |
| "Billion-fold" claims | replaced by measured KPIs + multiplication-path facts |
| Self-modifying protocols | disallowed by design: gate required (NFR-GOV-01) |
| LLM failure inside specialists | contracts check shape; verifier checks content; budgets cap blast radius |
