"""Issue -> PR bridge: label-gated modes, real git route, idempotency."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from _util import workspace
from engine.jobstore import JobStore
from scripts.issue_bridge import load_event, run_issue_event


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _repo(tmp: Path) -> Path:
    repo = tmp / "work"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "bot@x.com")
    _git(repo, "config", "user.name", "Bot")
    (repo / "README.md").write_text("# scratch\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    remote = tmp / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    _git(repo, "remote", "add", "origin", str(remote))
    return repo


def _event(tmp: Path, number: int = 7, labels: list[str] | None = None) -> Path:
    path = tmp / "event.json"
    path.write_text(json.dumps({
        "issue": {"number": number, "title": "Add parser", "body": "need a tokenizer",
                  "labels": [{"name": n} for n in (labels or ["factory"])]},
    }))
    return path


def test_load_event_requires_issue() -> None:
    with workspace(Path(".")) as tmp:
        path = tmp / "bad.json"
        path.write_text(json.dumps({"action": "opened"}))
        try:
            load_event(path)
            raise AssertionError("should have raised")
        except Exception as exc:  # noqa: BLE001
            assert "no issue.number" in str(exc)


def test_comment_mode_only_comments_no_branch() -> None:
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "jobs.db")
        calls = []

        def runner(cmd, cwd):
            calls.append(cmd)
            if cmd[0] == "gh":
                return 0, "commented", ""
            return subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                                  text=True, timeout=60).returncode, "", ""
        result = run_issue_event(_event(tmp), repo, store, mode="comment",
                                 runner=runner, dry=False)
        assert result["already"] is False
        assert result["job"]["status"] == "merged"
        assert result["job"]["comment"]["exit"] == 0
        assert any(c and c[0] == "gh" and c[1] == "issue" for c in calls)
        assert "bot/" not in _git(repo, "branch", "--list")
        assert store.stats()["jobs"] == 1


def test_branch_mode_pushes_to_remote_with_generated_artifacts() -> None:
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "jobs.db")
        result = run_issue_event(_event(tmp, 42), repo, store, mode="branch",
                                 dry=False)
        assert result["already"] is False
        entry = result["job"]
        assert entry["status"] == "merged"
        assert entry["branch"]["executed"] is True
        assert "bot/issue-42" in _git(repo, "branch", "--list")
        branches = subprocess.run(["git", "branch", "-r"], cwd=str(repo),
                                  capture_output=True, text=True).stdout
        assert "origin/bot/issue-42" in branches
        # generated artifacts landed in the repo and were committed
        assert (repo / "generated" / "issue-42" / "src" / "issue-42.py").exists()
        show = _git(repo, "show", "--stat", "--oneline", "HEAD")
        assert "generated/issue-42" in show


def test_pr_mode_uses_injected_gh() -> None:
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "jobs.db")
        calls = []

        def runner(cmd, cwd):
            calls.append(cmd)
            if cmd and cmd[0] == "gh":
                return 0, "https://github.com/x/pull/9", ""
            return subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                                  text=True, timeout=60).returncode, "", ""
        result = run_issue_event(_event(tmp, 9), repo, store, mode="pr",
                                 runner=runner, dry=False, gh_bin="gh")
        pr_cmds = [c for c in calls if c and c[0] == "gh" and "pr" in c]
        assert len(pr_cmds) >= 1
        assert "create" in pr_cmds[0]
        assert "--base" in pr_cmds[0] and "main" in pr_cmds[0]
        assert "bot/issue-9" in pr_cmds[0]
        comment_cmds = [c for c in calls if c and c[0] == "gh" and "issue" in c]
        assert comment_cmds and "9" in comment_cmds[0]


def test_idempotency_via_durable_store() -> None:
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "jobs.db")
        first = run_issue_event(_event(tmp, 11), repo, store, mode="comment",
                                dry=False)
        assert first["already"] is False
        second = run_issue_event(_event(tmp, 11), repo, store, mode="branch",
                                 dry=False)
        assert second["already"] is True
        assert store.stats()["jobs"] == 1
        assert "bot/issue-11" not in _git(repo, "branch", "--list")


def test_rust_style_fail_closed_on_bad_event() -> None:
    with workspace(Path(".")) as tmp:
        repo = _repo(tmp)
        store = JobStore(tmp / "jobs.db")
        bad = _event(tmp, 5)
        bad.write_text(json.dumps({"action": "edited"}))
        try:
            run_issue_event(bad, repo, store, mode="branch", dry=False)
            raise AssertionError("should have raised")
        except Exception as exc:  # noqa: BLE001
            assert "no issue.number" in str(exc)
