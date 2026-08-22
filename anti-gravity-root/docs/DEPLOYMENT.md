# Production deployment runbook

The artifact is no longer just a demo: it ships durability, hard deadlines,
authN and a real model backend.  This is the ops contract.

## 1. Minimum production configuration (env)

```bash
export AG_CONTROL_TOKEN="$(openssl rand -hex 32)"     # required, >= 16 chars
export AG_CONTROL_RATE_LIMIT=120
export AG_DB_PATH=/var/lib/terminus/jobs.db            # durable SQLite (WAL)
export AG_TRACE_DIR=/var/log/terminus/events
export AG_JOB_WALL_MS=1200000                          # hard job deadline
export AG_ENFORCE_LATENCY=1
# optional real model backend (fail-closed when unset)
export AG_LLM_BASE_URL=https://api.openai.com/v1
export AG_LLM_MODEL=gpt-4o-mini
export AG_LLM_API_KEY_ENV=AG_LLM_API_KEY
```

See `.env.example`. Config is fail-fast: a short token or bad integer aborts
boot (`engine/config.py`).

## 2. Run the control plane

```bash
python3 scripts/serve-terminus.py --port 8765 --host 0.0.0.0
# or via orchestrator:
python3 scripts/factory-orchestrator.py --serve --port 8765
```

Endpoints (see `TerminusControl`):
- `GET /healthz` — liveness (unauthenticated)
- `GET /metrics` — Prometheus text (unauthenticated, scrape contract)
- `GET /` — dashboard (read-only, human review)
- `GET/POST /api/*` — **Bearer-token required** (`Authorization: Bearer $AG_CONTROL_TOKEN`)
- `GET /.well-known/agent-card`, `/agents/<role>` — A2A discovery

Rate limiting: 60/min default per client IP on all API routes; 429 on overflow.

## 3. Containers (recommended)

```bash
docker compose up -d --build          # requires AG_CONTROL_TOKEN in shell
docker compose ps                     # healthcheck hits /healthz
```

`Dockerfile` is multi-stage: Rust kernel builds to a static binary in stage 1,
Python runtime in stage 2 (stdlib only, no pip step).  `compose` mounts
`workspaces/` and `research/validation-logs/` for persistence.

## 4. Durable jobs

```bash
python3 - <<'PY'
from engine.jobstore import JobStore
from factories.codegen.software_factory import SoftwareFactory, DryRunBackend
import asyncio
store = JobStore("workspaces/jobs.db")
factory = SoftwareFactory(root="workspaces", backend=DryRunBackend(), store=store)
report = asyncio.run(factory.run_job({"id": "job-1", "desc": "x"}))
PY
```

- Every phase (plan/specialists/merge) is journaled to SQLite (WAL).
- A crash mid-job leaves `running`; the next worker sees a stale heartbeat and
  recovers it (`orphaned` -> rerun).  Idempotency by `job_id`.
- Re-running a completed job returns the saved `JobReport` (no re-execution).
- Exactly-once is **not** claimed; idempotent re-execution + audit trail is.

## 5. Hard limits (enforced live)

- Per-role budget caps (tokens/cost/wall) — breach aborts, never partial spend.
- Per-job wall deadline (`job_wall_ms`) — cancelled via `asyncio.wait_for`.
- Per-latency-class deadline (HRT/SRT/DT, `enforce_latency`) — work cancelled.
- Recursion bounds (depth 3, fanout 4, cycle detection) in the meta-factory.

## 6. Model backend

`LLMFactoryBackend` (OpenAI-compatible) is the real adapter: structured-JSON
prompts per role, validated output schemas, strictly fail-closed (transport or
schema errors abort the job, never silently pass).  Swap `DryRunBackend` out in
one line; the factory/kernel policy is unchanged.

## 7. Ops notes

- Back up `workspaces/jobs.db` (SQLite: use `sqlite3 .backup`, not file copy).
- Trace files are JSONL per line; keys matching the redaction list are masked
  before write — verify with `grep` before shipping traces.
- Rotate `research/validation-logs/` (job-reported artifacts are there).
- Put TLS + ingress auth in front of the control plane for internet exposure;
  the plane itself is documented as local-trust + bearer token.
