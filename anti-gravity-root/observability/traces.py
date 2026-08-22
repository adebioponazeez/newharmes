"""Structured, append-only, secret-redacted traces (OTel-style JSON lines)."""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, TextIO


def _redact(value: Any, keys: frozenset[str], _key: str = "") -> Any:
    if isinstance(value, dict):
        return {
            k: ("***REDACTED***" if k.lower() in keys else _redact(v, keys, k))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v, keys) for v in value]
    return value


class Tracer:
    """Append-only structured event stream with a redaction policy.

    Events are JSON lines: one event per line, safe for jq, fluent-bit, or any
    OTel collector tailing the file.  No secret material is ever emitted:
    keys matching the policy secret list are redacted before serialization.
    """

    def __init__(self, sink: TextIO | Path | None = None,
                 redact_keys: frozenset[str] | None = None) -> None:
        from engine.policy import default_policy
        self.redact_keys = redact_keys or default_policy().secret_redaction
        self.events: list[dict[str, Any]] = []
        self._file = None
        if sink is not None:
            if isinstance(sink, Path):
                self._file = open(sink, "a", encoding="utf-8")
            else:
                self._file = sink

    def new_trace_id(self) -> str:
        return uuid.uuid4().hex[:16]

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]:
        event = {
            "ts": round(time.time(), 6),
            "event": event_type,
            "trace_id": fields.pop("trace_id", self.new_trace_id()),
            **fields,
        }
        safe = _redact(event, self.redact_keys)
        self.events.append(safe)
        if self._file is not None:
            self._file.write(json.dumps(safe) + "\n")
            self._file.flush()
        return safe

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
