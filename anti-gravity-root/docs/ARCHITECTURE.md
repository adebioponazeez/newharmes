# Architecture: how the 7 layers compose

**L12 definition (this build):** all seven layers shipped **and** the full
roadmap is implemented — v1 (kernel + protocols + factory), v2 (gated
meta-protocol evolution + Terminus cross-workspace sync + knowledge layer),
v3 (bounded recursive meta-factory + topology engine + scale harness).
87/87 tests green; measured scale baseline in `docs/KPI-DASHBOARD.md`.

```
                     ┌────────────────────────────────────────────┐
  L7  Meta-Architect │ MetaFactory (bounded recursion)            │
                     │   depth<=3 · fanout<=4 · cycle detection   │
                     │ KnowledgeStore (KSI-style shared KB)       │
                     │ TerminusBridge: publish/pull/conflict/     │
                     │   resolve across workspaces                │
                     └────────────────┬───────────────────────────┘
                                      │ approved candidates only
                     ┌────────────────▼───────────────────────────┐
  L4+ Evolution      │ ProtocolEvolutionGate: propose -> review   │
                     │ -> activate/reject (no silent mutation)    │
                     └────────────────┬───────────────────────────┘
                                      │ blueprint hash (pin/replay)
                     ┌────────────────▼───────────────────────────┐
  L6  Application    │ SoftwareFactory + AgentFactory             │
                     │ FactoryBackend seam = plug-and-play point  │
                     │   DryRunBackend | MCP/A2A | LangGraph | .. │
                     └───────────────┬────────────────────────────┘
                                     │ JobReport (trace_id, hash, budget)
                     ┌───────────────▼────────────────────────────┐
  L5  Orchestration  │ manager → architect/coder/tester/security   │
                     │  └→ independent verifier → merge verdict   │
                     │ retries(250/1000/4000ms) · idempotent keys  │
                     └───────────────┬────────────────────────────┘
                                     │ contract check (pre/post)
                     ┌───────────────▼────────────────────────────┐
  L4  Meta-Protocol  │ BehavioralContract registry + knowledge     │
                     │ accumulate + deterministic distill (sha256) │
                     └───────────────┬────────────────────────────┘
                                     │ MCP/A2A-shaped messages
                     ┌───────────────▼────────────────────────────┐
  L3  Protocols      │ mcp_a2a.py: JSON-RPC 2.0 envelope, AgentCard│
                     │ Task/Artifact · validation + spec versions  │
                     └───────────────┬────────────────────────────┘
                                     │ kernel.syscall gate
                     ┌───────────────▼────────────────────────────┐
  L2  Runtime        │ scoped workspace (path-escape rejected),    │
                     │ budget trackers, async dispatch             │
                     └───────────────┬────────────────────────────┘
                                     │ schedule(HRT/SRT/DT)
                     ┌───────────────▼────────────────────────────┐
  L1  Kernel         │ KernelEngine + Rust crate: registration,    │
                     │ short-lived tokens, default-deny + allow/   │
                     │ deny lists, budgets, audit, traces          │
                     └───────────────┬────────────────────────────┘
                                     │ seccomp/Landlock boundary
                     ┌───────────────▼────────────────────────────┐
     Host isolation  │ namespaces · cgroups · seccomp · Landlock  │
                     └────────────────────────────────────────────┘
```

## Key invariants (all test-enforced)

1. **Default-deny**: `applies(role, op)` → deny-list → allow-list → role grant.
   No capability exists before a token vests it.
2. **Short-lived identity**: token TTL from policy (900s), revocation is
   immediate, role can never be swapped mid-token.
3. **Shape vs content**: contracts verify structural shape; the independent
   `verifier` decides quality. A negative verdict is `verification_failed`,
   not an abort — that is what makes review meaningful.
4. **Fatal vs transient**: budget breach and contract violations abort
   immediately; only `TransientError` retries (capped backoff).
5. **One policy**: `kernel/policy.json` is parsed by Rust constants
   (pinned fingerprint) and the Python engine. Drift ⇒ CI failure.
6. **Everything recorded**: kernel decisions → audit + traces (redacted);
   jobs → JobReport with trace_id, protocol hash, budget snapshot.

## L12 scaling semantics

- **Parallel batch:** N issues → M isolated workspace roots → concurrency C
  (`scripts/scale-run.py`).  Each job still passes the kernel gate; budgets are
  per-agent (per factory), so one runaway job cannot starve others.
- **Topologies:** supervisor / hierarchical / swarm (majority quorum) /
  pipeline (fail-stop) / consensus (ratio quorum + judge).  All nodes are
  kernel-gated; a budget breach inside a topology becomes a node failure that
  flips the verdict — policy cannot be bypassed by orchestration shape.
- **Recursion (bounded):** a merged parent may spawn ≤4 children, each with its
  own factory + workspace + kernel.  Depth ≥ cap ⇒ `depth_capped` (recorded,
  never spawned); an issue already in its ancestry ⇒ `CycleDetected` (recorded
  as an error, contained).  This is the MetaSkill-Evolve lesson: recursive
  self-improvement is bounded on purpose.
- **Knowledge (persistent):** every child outcome is recorded in the shared
  KnowledgeStore (dedup by source+text); the parent's protocol distills the
  evidence and can be proposed for evolution — but only a reviewer can
  activate it.

## Plugin seam (L6 plug-and-play)

```python
class FactoryBackend(ABC):
    async def plan(self, issue) -> dict: ...
    async def execute(self, role, plan, workspace) -> dict: ...
    async def verify(self, plan, results, workspace) -> dict: ...

factory = SoftwareFactory(root="workspaces",
                          backend=LiveMcpA2ABackend(),   # <-- your swap
                          kernel=kernel)                  # shared gate
```

The backend returns `{ok, tokens, cost_usd, artifacts{relpath: content}, …}`;
the factory enforces policy, budgets and path confinement around it.
