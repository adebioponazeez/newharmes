#!/usr/bin/env python3
"""Kernel scale probe: 10k agents registered, 10k scheduled dispatches.

Prints registrations/sec, throughput, latency percentiles, denied rate.
Deterministic; used by CI (and by the KPI dashboard as automation, not as a
marketing number).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.kernel import KernelEngine  # noqa: E402

N = 10_000


def main() -> int:
    k = KernelEngine()

    t0 = time.perf_counter()
    for i in range(N):
        k.register(f"a{i}", "coder")
    reg_s = N / max(time.perf_counter() - t0, 1e-9)

    tokens = sorted(
        (t for t in k._tokens.values() if t.agent_id.startswith("a")),
        key=lambda t: t.agent_id,
    )[:N]

    t0 = time.perf_counter()
    for tok in tokens:
        k.schedule(tok.agent_id, tok, "DT", lambda: (10, 0.001, "ok"))
    elapsed = max(time.perf_counter() - t0, 1e-9)

    snap = k.metrics.snapshot()
    hist = snap["histogram:kernel.latency_ms{latency_class=DT}"]
    denied = snap.get("counter:kernel.syscalls.denied", 0)
    print(f"registrations: {N} in {reg_s:.0f} reg/s")
    print(f"dispatches:    {N} in {elapsed:.2f}s = {N / elapsed:.0f}/s")
    print(f"latency p50={hist['p50']:.2f}ms p95={hist['p95']:.2f}ms p99={hist['p99']:.2f}ms")
    print(f"denied syscalls: {denied}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
