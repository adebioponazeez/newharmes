#!/usr/bin/env python3
"""Batch job orchestrator for the Anti-Gravity software factory (L5-L7).

Usage:
    python3 scripts/factory-orchestrator.py --jobs jobs.json
    python3 scripts/factory-orchestrator.py --job kernel-v1 "multi-agent scheduler"

Every job runs through the kernel gate + contracts + independent verification,
writes artifacts into workspaces/project-specific/<issue>-<job>/ and appends a
validation log under research/validation-logs/.  Deterministic offline backend
by default (plug-and-play); swap FactoryBackend for a live MCP/A2A backend
without touching this script.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factories.codegen.software_factory import SoftwareFactory  # noqa: E402


async def run_batch(factory: SoftwareFactory, jobs: list[dict]) -> list[dict]:
    reports = []
    for job in jobs:
        report = await factory.run_job(job)
        data = report.to_dict()
        try:
            data["workspace"] = str(Path(report.workspace).relative_to(ROOT))
        except ValueError:
            pass
        reports.append(data)
        print(f"[{report.status:>20}] {report.job_id} {report.issue_id} "
              f"hash={report.protocol_hash} artifacts={len(report.artifacts_written)}")
        if report.error:
            print(f"    error: {report.error}")
    return reports


def main() -> int:
    ap = argparse.ArgumentParser(description="Anti-Gravity factory orchestrator")
    ap.add_argument("--jobs", type=Path, help="JSON file with a list of issue objects")
    ap.add_argument("--job", nargs=2, metavar=("ID", "DESC"), help="run a single job")
    ap.add_argument("--root", type=Path, default=Path("workspaces"), help="workspace root")
    ap.add_argument("--meta", action="store_true",
                    help="L7 mode: run jobs through the recursive MetaFactory")
    ap.add_argument("--topology", choices=["supervisor", "hierarchical", "swarm",
                                           "pipeline", "consensus"],
                    help="run a single topology simulation")
    args = ap.parse_args()

    if args.topology:
        from protocols.orchestration.topologies import (
            DefaultTopologyBackend, Topology, TopologyEngine,
        )
        engine = TopologyEngine(backend=DefaultTopologyBackend())
        run = asyncio.run(engine.run(Topology(args.topology), {"id": "orchestrator-demo"},
                                     workers=3))
        print(json.dumps(run.to_dict(), indent=2))
        return 0

    if args.job:
        jobs = [{"id": args.job[0], "desc": args.job[1]}]
    elif args.jobs and args.jobs.exists():
        jobs = json.loads(args.jobs.read_text())
    else:
        ap.print_help()
        return 2

    if args.meta:
        from factories.meta_factory.meta_factory import MetaFactory
        factory = MetaFactory(root=args.root)
        reports = [asyncio.run(factory.run(job)).to_dict() for job in jobs]
        print(json.dumps({"mode": "meta-factory", "runs": reports}, indent=2))
        return 0

    factory = SoftwareFactory(root=args.root)
    reports = asyncio.run(run_batch(factory, jobs))

    log_dir = ROOT / "research" / "validation-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log = {
        "run_id": f"orchestrator-{stamp}",
        "policy_fingerprint": factory.policy.fingerprint(),
        "protocol_hash": factory.meta.distill().hash,
        "jobs": reports,
        "metrics": factory.metrics.snapshot(),
        "audit_events": len(factory.tracer.events),
    }
    out = log_dir / f"run-{stamp}.json"
    out.write_text(json.dumps(log, indent=2) + "\n")
    print(f"\nvalidation log: {out.relative_to(ROOT)}")
    print(f"jobs: {len(reports)} merged={sum(1 for r in reports if r['merged'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
