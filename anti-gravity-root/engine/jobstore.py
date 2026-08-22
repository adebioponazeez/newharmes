"""Durable job ledger + queue (SQLite, WAL, crash-recoverable).

Real production needs state that survives process death.  This store gives:
  * `jobs` table (idempotency key, status, payload, heartbeat)
  * `tasks` table (per-role records for replay/audit)
  * `events` table (append-only event log)
  * migrations via `PRAGMA user_version`
  * a "running" job whose heartbeat is stale is recovered as `orphaned` and
    re-run (deterministic backends => idempotent re-execution)

Exactly-once is NOT claimed -- no distributed system gets it for free.  We
provide idempotent re-execution + an audit trail, which is the honest, robust
contract.  stdlib only (sqlite3).  Default `store=None` keeps the factory's
legacy in-memory behaviour; production passes a JobStore.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class JobStoreError(RuntimeError):
    pass


MIGRATIONS = [
    # v1
    """
    CREATE TABLE jobs (
        job_id       TEXT PRIMARY KEY,
        issue_id     TEXT NOT NULL,
        status       TEXT NOT NULL,          -- pending|running|merged|verification_failed|aborted|orphaned
        workspace    TEXT,
        trace_id     TEXT,
        protocol_hash TEXT,
        payload      TEXT,                   -- JobReport.to_dict() JSON
        attempts     INTEGER NOT NULL DEFAULT 0,
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL
    );
    CREATE TABLE tasks (
        task_id      INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id       TEXT NOT NULL REFERENCES jobs(job_id),
        role         TEXT NOT NULL,
        status       TEXT NOT NULL,
        tokens       INTEGER NOT NULL DEFAULT 0,
        cost_usd     REAL NOT NULL DEFAULT 0,
        wall_ms      INTEGER NOT NULL DEFAULT 0,
        error        TEXT,
        ts           REAL NOT NULL
    );
    CREATE INDEX idx_tasks_job ON tasks(job_id);
    CREATE TABLE events (
        event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id       TEXT NOT NULL REFERENCES jobs(job_id),
        kind         TEXT NOT NULL,
        ts           REAL NOT NULL,
        data         TEXT
    );
    CREATE INDEX idx_events_job ON events(job_id);
    """,
]


class JobStore:
    def __init__(self, path: str | Path, stale_seconds: float = 60.0) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: factory may run across asyncio boundaries;
        # sqlite serialises short transactions internally.
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.stale_seconds = stale_seconds
        self._recoveries = 0
        self._recovery_latency_ms = 0.0
        self.migrate()

    def migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for i in range(version, len(MIGRATIONS)):
            with self._conn:
                self._conn.executescript(MIGRATIONS[i])
                self._conn.execute(f"PRAGMA user_version={i + 1}")

    # -- lifecycle ----------------------------------------------------------
    def begin(self, job_id: str, issue_id: str, trace_id: str,
              status: str = "pending") -> str:
        """Create or re-enter a job. Returns 'created' or 'resumed'.

        A `running` job with a stale heartbeat becomes `orphaned`, allowing
        the next worker to take over (crash recovery).  The detection latency
        is journaled so MTTR (mean time to recovery) is measurable.
        """
        now = time.time()
        row = self.get(job_id)
        if row is not None:
            if row["status"] in ("running", "pending") and \
                    now - row["updated_at"] > self.stale_seconds:
                detection_latency = now - row["updated_at"]
                with self._conn:
                    self._conn.execute(
                        "UPDATE jobs SET status='orphaned', updated_at=? WHERE job_id=?",
                        (now, job_id))
                self._recoveries += 1
                self._recovery_latency_ms = detection_latency * 1000.0
                self.event(job_id, "job.orphaned",
                           {"reason": "stale heartbeat",
                            "detection_latency_s": round(detection_latency, 3)})
                return "resumed"
            with self._conn:
                self._conn.execute(
                    "UPDATE jobs SET issue_id=?, trace_id=?, updated_at=? WHERE job_id=?",
                    (issue_id, trace_id, now, job_id))
            return "resumed"
        with self._conn:
            self._conn.execute(
                "INSERT INTO jobs(job_id, issue_id, status, trace_id, attempts, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                (job_id, issue_id, status, trace_id, 0, now, now))
        self.event(job_id, "job.created", {"issue_id": issue_id})
        return "created"

    # -- reliability metrics -------------------------------------------------
    @property
    def recoveries(self) -> int:
        return self._recoveries

    @property
    def recovery_latency_ms(self) -> float:
        return self._recovery_latency_ms

    def finish(self, job_id: str, status: str, payload: dict[str, Any]) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE jobs SET status=?, payload=?, workspace=?, protocol_hash=?, "
                "updated_at=? WHERE job_id=?",
                (status, json.dumps(payload), payload.get("workspace", ""),
                 payload.get("protocol_hash", ""), time.time(), job_id))
        self.event(job_id, f"job.{status}", {"status": status})

    def record_task(self, job_id: str, role: str, status: str,
                    tokens: int, cost_usd: float, wall_ms: int,
                    error: str = "") -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO tasks(job_id, role, status, tokens, cost_usd, wall_ms, "
                "error, ts) VALUES(?,?,?,?,?,?,?,?)",
                (job_id, role, status, int(tokens), float(cost_usd), int(wall_ms),
                 error or None, time.time()))
            self._conn.execute(
                "UPDATE jobs SET updated_at=? WHERE job_id=?", (time.time(), job_id))

    def touch(self, job_id: str) -> None:
        with self._conn:
            self._conn.execute("UPDATE jobs SET updated_at=? WHERE job_id=?",
                               (time.time(), job_id))

    def event(self, job_id: str, kind: str, data: dict[str, Any] | None = None) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO events(job_id, kind, ts, data) VALUES(?,?,?,?)",
                (job_id, kind, time.time(),
                 json.dumps(data or {}, separators=(",", ":"))))

    # -- queries ------------------------------------------------------------
    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            return None
        keys = [d[0] for d in self._conn.execute("SELECT * FROM jobs").description]
        out = dict(zip(keys, row))
        out["payload"] = json.loads(out["payload"]) if out.get("payload") else {}
        return out

    def tasks(self, job_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT role, status, tokens, cost_usd, wall_ms, error, ts "
            "FROM tasks WHERE job_id=? ORDER BY task_id", (job_id,)).fetchall()
        return [dict(zip(("role", "status", "tokens", "cost_usd", "wall_ms",
                          "error", "ts"), r)) for r in rows]

    def events(self, job_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT kind, ts, data FROM events WHERE job_id=? ORDER BY event_id",
            (job_id,)).fetchall()
        return [{"kind": k, "ts": t, "data": json.loads(d) if d else {}}
                for k, t, d in rows]

    def stats(self) -> dict[str, Any]:
        counts = dict(self._conn.execute(
            "SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
        return {"jobs": sum(counts.values()), "by_status": counts,
                "events": self._conn.execute(
                    "SELECT COUNT(*) FROM events").fetchone()[0],
                "recoveries": self._recoveries,
                "recovery_latency_ms": round(self._recovery_latency_ms, 2)}

    def close(self) -> None:
        self._conn.close()
