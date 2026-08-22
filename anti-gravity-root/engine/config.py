"""Production configuration from the environment (fail-fast, no secrets logged).

All settings come from `AG_*` variables; defaults are safe for dev, but the
production runbook sets AG_CONTROL_TOKEN and a durable AG_DB_PATH.  Anything
missing/malformed raises ConfigError at startup -- we refuse to boot half
configured.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    root: Path
    db_path: Path
    control_port: int
    control_token: str | None
    control_rate_limit_per_min: int
    trace_dir: Path
    llm_base_url: str | None
    llm_model: str
    llm_api_key_env: str
    job_wall_ms: int
    enforce_latency: bool

    @classmethod
    def load(cls, env: dict[str, str] | None = None) -> "Config":
        env = dict(os.environ if env is None else env)
        root = Path(env.get("AG_ROOT", ".")).resolve()
        try:
            port = int(env.get("AG_CONTROL_PORT", "8765"))
            rate = int(env.get("AG_CONTROL_RATE_LIMIT", "60"))
            job_wall = int(env.get("AG_JOB_WALL_MS", "1200000"))
        except ValueError as exc:
            raise ConfigError(f"invalid numeric AG_ env value: {exc}") from exc

        token = env.get("AG_CONTROL_TOKEN") or None
        if token and len(token) < 16:
            raise ConfigError("AG_CONTROL_TOKEN must be >= 16 chars")
        db_path = Path(env.get("AG_DB_PATH", str(root / "workspaces" / "jobs.db")))
        return cls(
            root=root,
            db_path=db_path,
            control_port=port,
            control_token=token,
            control_rate_limit_per_min=max(1, rate),
            trace_dir=Path(env.get("AG_TRACE_DIR", str(root / "research" / "validation-logs"))),
            llm_base_url=env.get("AG_LLM_BASE_URL") or None,
            llm_model=env.get("AG_LLM_MODEL", "gpt-4o-mini"),
            llm_api_key_env=env.get("AG_LLM_API_KEY_ENV", "AG_LLM_API_KEY"),
            job_wall_ms=max(1_000, job_wall),
            enforce_latency=env.get("AG_ENFORCE_LATENCY", "1") not in ("0", "false", "no"),
        )
