#!/usr/bin/env python3
"""GitHub issue -> factory -> PR bridge (driven by .github/workflows/issue-to-pr.yml).

Opt-in automation, no surprises:
  * mode `comment` (default): run the job, post a summary comment, no git.
  * mode `branch`: run + stage `generated/<slug>/`, commit, push an optional
    branch (no PR).
  * mode `pr`: everything above + `gh pr create`.

Safety:
  * idempotent per issue: `job_id = issue-<number>`; a merged job in the
    durable store short-circuits to "already processed".
  * git/gh failures are recorded in the result, never silently swallowed.
  * `--dry` is the default; the GitHub workflow passes `--no-dry` explicitly.
  * artifacts are copied from the (temp) factory workspace into
    `generated/<slug>/` inside the repo before commit -- nothing outside the
    repo is touched, and the durable store lives in $RUNNER_TEMP.

Usage:
  python3 scripts/issue_bridge.py --event "$GITHUB_EVENT_PATH" \
      --repo "$GITHUB_WORKSPACE" --db "$RUNNER_TEMP/jobs.db" \
      --mode pr --no-dry
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.jobstore import JobStore  # noqa: E402
from factories.codegen.software_factory import (  # noqa: E402
    DryRunBackend,
    SoftwareFactory,
)
from scripts.pr_pipeline import PRPipelineError  # noqa: E402

Runner = Callable[[list[str], Path], tuple[int, str, str]]


def _default_runner(cmd: list[str], cwd: Path) -> tuple[int, str, str]:
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                       timeout=180)
    return r.returncode, r.stdout, r.stderr


class IssueBridgeError(RuntimeError):
    pass


def load_event(path: Path | str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    issue = data.get("issue") or {}
    if not issue.get("number"):
        raise IssueBridgeError("event has no issue.number")
    return issue


def build_job(issue: dict[str, Any]) -> dict[str, str]:
    number = int(issue["number"])
    title = str(issue.get("title", ""))[:200]
    body = str(issue.get("body") or "")[:1800]
    return {"id": f"issue-{number}",
            "desc": f"{title}\n\n{body}".strip()}


def copy_artifacts(report, repo: Path, slug: str) -> Path:
    """Copy the factory's artifacts into the repo under generated/<slug>/."""
    staging = repo / "generated" / slug
    copied: list[str] = []
    for rel in report.artifacts_written:
        src = Path(report.workspace) / rel
        if not src.is_file():
            continue
        dest = staging / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied.append(rel)
    return staging if copied else staging  # staging dir created regardless


def git_route(repo: Path, branch: str, message: str, runner: Runner,
              push: bool, pr: bool, base: str, gh_bin: str, dry: bool,
              pr_body: str) -> dict[str, Any]:
    commands: list[list[str]] = [
        ["git", "checkout", "-b", branch],
        ["git", "add", "-A"],
        ["git", "commit", "-m", message],
    ]
    if push:
        commands.append(["git", "push", "-u", "origin", branch])
    if pr:
        commands.append([gh_bin, "pr", "create", "--base", base, "--head", branch,
                         "--title", message.split(":")[0],
                         "--body", pr_body])
    log: dict[str, Any] = {"branch": branch,
                           "commands": [shlex.join(c) for c in commands],
                           "executed": False,
                           "dry_run": dry}
    if dry:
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


def comment_text(entry: dict[str, Any], mode: str) -> str:
    return (
        f"**ApexForge factory** (mode `{mode}`)\n\n"
        f"- status: `{entry['status']}`\n"
        f"- job: `{entry['job_id']}`\n"
        f"- trace: `{entry['trace_id']}`\n"
        f"- artifacts: {', '.join(entry['artifacts']) or 'n/a'}\n"
    )


def run_issue_event(event_path: Path, repo: Path, store: JobStore,
                    mode: str = "comment", push: bool | None = None,
                    base: str = "main", branch_prefix: str = "bot/",
                    backend=None, runner: Runner | None = None,
                    gh_bin: str = "gh", dry: bool = True) -> dict[str, Any]:
    runner = runner or _default_runner
    issue = load_event(event_path)
    number = int(issue["number"])
    job_id = f"issue-{number}"
    slug = f"issue-{number}"

    saved = store.get(job_id)
    if saved is not None and saved["status"] in ("merged", "verification_failed"):
        return {"already": True, "job_id": job_id,
                "status": saved["status"], "issue": number,
                "note": "job already in durable store; skipped re-execution"}

    with tempfile.TemporaryDirectory(prefix="ag-issue-") as tmp:
        factory = SoftwareFactory(root=Path(tmp), backend=backend or DryRunBackend(),
                                  store=store)
        report = asyncio.run(factory.run_job(build_job(issue), job_id=job_id))
        # Stage + route INSIDE the context: the factory workspace must exist
        # for copy_artifacts; git/gh only touch the checkout and are safe here.
        entry = {"issue": number, "job_id": report.job_id, "status": report.status,
                 "trace_id": report.trace_id, "artifacts": report.artifacts_written,
                 "error": report.error}
        mode = mode or ("pr" if _has_label(issue, "factory")
                        else "branch" if _has_label(issue, "factory-dry")
                        else "comment")
        do_push = push if push is not None else mode in ("branch", "pr")
        do_pr = mode == "pr"
        if report.status == "merged" and (do_push or do_pr):
            branch = f"{branch_prefix}{slug}"
            copy_artifacts(report, repo, slug)
            body = comment_text(entry, mode) + "\n_Part of the ApexForge autonomous factory._"
            entry["branch"] = git_route(repo, branch,
                                        f"{slug}: factory merged {report.issue_id}",
                                        runner, do_push, do_pr, base, gh_bin, dry, body)

    if not dry:
        try:
            code, out, err = runner([gh_bin, "issue", "comment", str(number),
                                     "--body", comment_text(entry, mode)], repo)
            entry["comment"] = {"exit": code, "out": out[-200:], "err": err[-200:]}
        except PRPipelineError as exc:
            entry["comment"] = {"error": str(exc)}

    return {"already": False, "mode": mode, "issue": number, "job": entry}


def _has_label(issue: dict[str, Any], name: str) -> bool:
    return any(label.get("name") == name for label in issue.get("labels", []))


def main() -> int:
    ap = argparse.ArgumentParser(description="GitHub issue -> factory -> PR bridge")
    ap.add_argument("--event", type=Path, required=True, help="GITHUB_EVENT_PATH")
    ap.add_argument("--repo", type=Path, required=True, help="checkout root")
    ap.add_argument("--db", type=Path, required=True, help="durable job store")
    ap.add_argument("--mode", choices=["comment", "branch", "pr"], default="comment")
    ap.add_argument("--base", default="main")
    ap.add_argument("--branch-prefix", default="bot/")
    ap.add_argument("--gh", default="gh")
    ap.add_argument("--no-dry", action="store_true", help="execute git/gh")
    args = ap.parse_args()

    repo = args.repo.resolve()
    if not (repo / ".git").exists():
        print(f"error: {repo} is not a git repository", file=sys.stderr)
        return 2
    store = JobStore(args.db)
    try:
        result = run_issue_event(args.event, repo, store, mode=args.mode,
                                 base=args.base, branch_prefix=args.branch_prefix,
                                 gh_bin=args.gh, dry=not args.no_dry)
    finally:
        store.close()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
