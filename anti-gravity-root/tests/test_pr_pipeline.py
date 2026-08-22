"""PR automation route: issue -> factory -> branch/commit/PR (proved on scratch repo)."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from _util import workspace
from engine.jobstore import JobStore
from scripts.pr_pipeline import run_pr_pipeline


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _repo(tmp: Path) -> Path:
    repo = tmp / "work"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "bot@example.com")
    _git(repo, "config", "user.name", "Factory Bot")
    (repo / "README.md").write_text("# scratch\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial")
    # local bare remote so push works end-to-end
    remote = tmp / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    _git(repo, "remote", "add", "origin", str(remote))
    return repo


def test_pipeline_dry_run_produces_artifacts_and_plans_commands():
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "pr.db")
        result = run_pr_pipeline(
            [{"id": "issue-1", "desc": "add feature"}], repo, store,
            push=True, pr=True, dry=True)
        entry = result["results"][0]
        assert entry["status"] == "merged"
        route = entry["branch"]
        assert route["branch"] == "bot/issue-1"
        assert any("git checkout -b" in c for c in route["commands"])
        assert any("pr create" in c for c in route["commands"])
        # dry-run: no bot branch actually created
        assert "bot/issue-1" not in _git(repo, "branch", "--list")
        assert store.stats()["jobs"] == 1


def test_pipeline_real_push_to_local_remote():
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "pr.db")
        result = run_pr_pipeline(
            [{"id": "issue-2", "desc": "ship it"}], repo, store,
            push=True, dry=False)
        entry = result["results"][0]
        assert entry["status"] == "merged"
        assert entry["branch"]["executed"] is True
        # branch exists and was pushed to the local remote
        assert "bot/issue-2" in _git(repo, "branch", "--list")
        branches = subprocess.run(
            ["git", "branch", "-r"], cwd=str(repo), capture_output=True,
            text=True).stdout
        assert "origin/bot/issue-2" in branches
        # commit contains the factory artifacts
        files = _git(repo, "show", "--stat", "--oneline", "HEAD")
        assert "job-report.json" in files or "src" in files


def test_pipeline_pr_command_recorded_and_gh_injected():
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "pr.db")
        calls = []

        def fake_gh(cmd, cwd):
            calls.append(list(cmd))
            return 0, "", "PR URL: http://fake/1"

        result = run_pr_pipeline(
            [{"id": "issue-3", "desc": "open pr"}], repo, store,
            push=True, pr=True, dry=False, gh_bin="gh", runner=fake_gh)
        entry = result["results"][0]
        pr_cmd = [c for c in calls if c and c[0] == "gh"]
        assert len(pr_cmd) == 1
        args = pr_cmd[0]
        assert "pr" in args and "create" in args
        assert "--base" in args and "main" in args
        assert "bot/issue-3" in args
        assert "autonomous change" in args[-1].lower() or "--title" in args


def test_pipeline_failure_is_recorded_not_fatal():
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "pr.db")

        def failing(cmd, cwd):
            return 128, "", "fatal: not a git repository"

        result = run_pr_pipeline(
            [{"id": "issue-4", "desc": "x"}], repo, store,
            push=True, dry=False, runner=failing)
        entry = result["results"][0]
        # the factory job still merged; the git failure is recorded, not fatal
        assert entry["status"] == "merged"
        assert entry["branch"]["executed"] is False
        assert "step failed" in entry["branch"]["pr_error"]
