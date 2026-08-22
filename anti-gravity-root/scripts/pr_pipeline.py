#!/usr/bin/env python3
"""Issue -> PR automation route (full software-factory PR pipeline).

Connects the factory's outer loop to real source control with an explicit,
safe progression:

  job file -> SoftwareFactory(job) [kernel gate + store] -> artifacts
           -> (optional) git branch in a WORKING REPO
           -> commit -> (optional) `gh pr create` -> review + merge notes

Safety:
  * `--push` / `--pr` default OFF; mode is explicit.
  * `--repo` is checked before touching it; dry-run prints the exact commands.
  * git/gh calls go through an injectable `runner` so tests can prove the
    route on a scratch repo without touching this repository.
  * Reuses the durable JobStore: a crash mid-PR resumes from the last journal.

Usage (dry run):
  python3 scripts/pr_pipeline.py --jobs jobs.json --repo /path/to/repo

Usage (real, explicit):
  python3 scripts/pr_pipeline.py --jobs jobs.json --repo /path/to/repo \
      --push --pr --base main --branch-prefix bot/
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.jobstore import JobStore  # noqa: E402
from factories.codegen.software_factory import (  # noqa: E402
    DryRunBackend,
    SoftwareFactory,
)


def _default_runner(cmd: list[str], cwd: Path) -> tuple[int, str, str]:
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout, r.stderr


class PRPipelineError(RuntimeError):
    pass


def run_pr_pipeline(jobs: list[dict], repo: Path, store: JobStore,
                    push: bool = False, pr: bool = False,
                    base: str = "main", branch_prefix: str = "bot/",
                    backend=None, runner=None, dry: bool = True,
                    gh_bin: str = "gh") -> dict:
    """Run jobs and (optionally) turn merged work into real PRs."""
    runner = runner or _default_runner
    backend = backend or DryRunBackend()
    factory = SoftwareFactory(root=repo / "workspaces", backend=backend, store=store)
    results = []
    for job in jobs:
        report = asyncio.run(factory.run_job(job))
        entry = {"issue_id": report.issue_id, "status": report.status,
                 "job_id": report.job_id, "workspace": report.workspace,
                 "artifacts": report.artifacts_written}
        if report.status == "merged" and (push or pr):
            branch = f"{branch_prefix}{report.issue_id}"
            try:
                entry["branch"] = _git_route(repo, branch, report, runner, push, pr,
                                             base, gh_bin, dry, entry)
            except PRPipelineError as exc:
                # A git/gh failure must not kill the batch: record it and move on.
                entry["branch"] = {"branch": branch, "executed": False,
                                   "pr_error": str(exc)}
        results.append(entry)
    return {"results": results,
            "store_stats": store.stats(),
            "mode": {"push": push, "pr": pr, "dry": dry}}


def _git_route(repo: Path, branch: str, report, runner, push: bool, pr: bool,
               base: str, gh_bin: str, dry: bool, entry: dict) -> dict:
    """Branch -> commit -> push -> PR; each command is recorded, not assumed."""
    commands: list[list[str]] = [
        ["git", "checkout", "-b", branch],
        ["git", "add", "-A"],
        ["git", "commit", "-m", f"{report.issue_id}: {report.status} "
                                f"(factory job {report.job_id})"],
    ]
    if push:
        commands.append(["git", "push", "-u", "origin", branch])
    if pr:
        commands.append([gh_bin, "pr", "create", "--base", base, "--head", branch,
                         "--title", f"[bot] {report.issue_id}: autonomous change",
                         "--body", _pr_body(report)])
    log: dict = {"branch": branch, "commands": [shlex.join(c) for c in commands],
                 "executed": False}
    if not push and not pr:
        return log
    if dry:
        log["dry_run"] = True
        return log
    for cmd in commands:
        code, out, err = runner(cmd, repo)
        log.setdefault("steps", []).append({
            "cmd": shlex.join(cmd), "exit": code,
            "out": out[-300:], "err": err[-300:]})
        if code != 0:
            raise PRPipelineError(f"step failed: {shlex.join(cmd)}\n{err[-500:]}")
    log["executed"] = True
    return log


def _pr_body(report) -> str:
    import inspect
    return (f"Autonomous change from ApexForge factory job `{report.job_id}`.\n\n"
            f"- status: {report.status}\n- trace: {report.trace_id}\n"
            f"- protocol: {report.protocol_hash}\n"
            f"- artifacts: {', '.join(report.artifacts_written) or 'n/a'}\n\n"
            "Independent verifier + kernel gate passed (see job-report.json).")


def main() -> int:
    ap = argparse.ArgumentParser(description="Issue -> PR automation route")
    ap.add_argument("--jobs", type=Path, required=True)
    ap.add_argument("--repo", type=Path, required=True,
                    help="working checkout to operate on")
    ap.add_argument("--db", type=Path, default=ROOT / "workspaces" / "pr-pipeline.db")
    ap.add_argument("--push", action="store_true", help="push the branch")
    ap.add_argument("--pr", action="store_true", help="create a PR with gh")
    ap.add_argument("--base", default="main")
    ap.add_argument("--branch-prefix", default="bot/")
    ap.add_argument("--gh", default="gh")
    ap.add_argument("--no-dry", action="store_true",
                    help="actually execute git/gh (default is dry-run)")
    args = ap.parse_args()

    repo = args.repo.resolve()
    if not (repo / ".git").exists():
        print(f"error: {repo} is not a git repository", file=sys.stderr)
        return 2
    jobs = json.loads(args.jobs.read_text())
    store = JobStore(args.db)
    try:
        result = run_pr_pipeline(
            jobs, repo, store,
            push=args.push, pr=args.pr, base=args.base,
            branch_prefix=args.branch_prefix, dry=not args.no_dry, gh_bin=args.gh)
    finally:
        store.close()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
