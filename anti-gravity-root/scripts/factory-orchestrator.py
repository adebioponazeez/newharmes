#!/usr/bin/env python3
"""Batch job orchestrator for the Anti-Gravity software factory (L5-L7).

Usage:
    python3 scripts/factory-orchestrator.py --jobs jobs.json
    python3 scripts/factory-orchestrator.py --job kernel-v1 "multi-agent scheduler"
    python3 scripts/factory-orchestrator.py --meta --jobs jobs.json   # recursive (L7)
    python3 scripts/factory-orchestrator.py --topology swarm          # simulation
    python3 scripts/factory-orchestrator.py --backend mcp --jobs jobs.json
        # real MCP stdio transport; --mcp-cmd points at any conformance server

Every job runs through the kernel gate + contracts + independent verification
and records evidence under research/validation-logs/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factories.codegen.software_factory import SoftwareFactory  # noqa: E402


def _make_judge(args: argparse.Namespace):
    if args.judge == "none":
        return None
    if args.judge == "rule":
        from protocols.verification.http_judge import RuleJudge
        return RuleJudge()
    if args.judge == "http":
        from protocols.verification.http_judge import OpenAICompatibleJudge
        if not __import__("os").environ.get("AG_JUDGE_BASE_URL"):
            print("[judge] --judge http requires AG_JUDGE_BASE_URL "
                  "(OpenAI-compatible endpoint)", file=sys.stderr)
            return None
        return OpenAICompatibleJudge()
    return None


async def _make_backend(args: argparse.Namespace):
    """Backend seam: dry reference or a real MCP stdio server."""
    if args.backend == "mcp":
        from factories.codegen.mcp_backend import McpFactoryBackend
        from protocols.base.mcp_stdio import McpStdioClient
        command = shlex.split(args.mcp_cmd)
        print(f"[backend] MCP stdio: {command}", flush=True)
        client = McpStdioClient(command, cwd=ROOT)
        await client.connect()
        tools = await client.tools_list()
        print(f"[backend] connected to {client.server_info.get('name', '?')} "
              f"tools={[t['name'] for t in tools]}", flush=True)
        return McpFactoryBackend(client), client
    return None, None


async def execute(args: argparse.Namespace, jobs: list[dict], backend, client) -> int:
    if args.meta:
        from factories.meta_factory.meta_factory import MetaFactory
        factory = MetaFactory(root=args.root, backend=backend)
        reports = [await factory.run(job) for job in jobs]
        print(json.dumps({"mode": "meta-factory",
                          "runs": [r.to_dict() for r in reports]}, indent=2))
        return 0

    from factories.codegen.software_factory import DryRunBackend
    judge = _make_judge(args)
    factory = SoftwareFactory(root=args.root, backend=backend or DryRunBackend(),
                              judge=judge)

    if judge is not None:
        print(f"[judge] external gate enabled: {type(judge).__name__}", flush=True)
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

    log_dir = ROOT / "research" / "validation-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log = {
        "run_id": f"orchestrator-{stamp}",
        "backend": args.backend,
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


def main() -> int:
    ap = argparse.ArgumentParser(description="Anti-Gravity factory orchestrator")
    ap.add_argument("--jobs", type=Path, help="JSON file with a list of issue objects")
    ap.add_argument("--job", nargs=2, metavar=("ID", "DESC"), help="run a single job")
    ap.add_argument("--root", type=Path, default=Path("workspaces"), help="workspace root")
    ap.add_argument("--meta", action="store_true", help="L7 recursive MetaFactory mode")
    ap.add_argument("--backend", choices=["dry", "mcp"], default="dry",
                    help="backend seam (dry = deterministic reference)")
    ap.add_argument("--mcp-cmd", default="python3 scripts/demo_mcp_server.py",
                    help="MCP server command (stdio transport)")
    ap.add_argument("--judge", choices=["none", "rule", "http"], default="none",
                    help="external judge gate (rule = offline deterministic; "
                         "http = OpenAI-compatible, fail-closed)")
    ap.add_argument("--serve", action="store_true",
                    help="serve the Terminus human-review control plane")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--topology", choices=["supervisor", "hierarchical", "swarm",
                                           "pipeline", "consensus"],
                    help="run a single topology simulation")
    args = ap.parse_args()

    if args.serve:
        from factories.meta_factory.terminus_http import serve_control
        return serve_control(args.port)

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

    async def _run() -> int:
        backend, client = await _make_backend(args)
        try:
            return await execute(args, jobs, backend, client)
        finally:
            if client is not None:
                await client.close()

    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
