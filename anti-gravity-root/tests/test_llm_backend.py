"""Real LLM backend adapter: structured JSON contract, fail-closed."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from _util import workspace
from factories.codegen.llm_agent import LLMFactoryBackend
from factories.codegen.software_factory import FactoryError, SoftwareFactory


def _run(coro):
    return asyncio.run(coro)


def _stub_transport():
    """Deterministic OpenAI-compatible stub: role-aware JSON responses."""
    def transport(body: dict) -> dict:
        user = body["messages"][1]["content"]  # json user payload
        payload = json.loads(user)
        role = payload.get("role", "")
        if "issue" in payload:  # plan request
            issue_id = payload["issue"].get("id", "task")
            return _completion({"ready": True, "summary": "implement task",
                                "steps": ["design", "implement", "test", "audit"],
                                "target": f"src/{issue_id}.py"})
        if "results" in payload:  # verify request
            return _completion({"ok": True, "tokens": 50, "cost_usd": 0.005,
                                "checks": {"tests_passed": True, "security_ok": True},
                                "reason": "all good", "reviewer": "verifier"})
        if role == "architect":
            return _completion({"ok": True, "tokens": 100, "cost_usd": 0.01,
                                "artifacts": {"design.md": "# Design"}})
        if role == "coder":
            target = payload["plan"].get("target", "src/task.py")
            return _completion({"ok": True, "tokens": 200, "cost_usd": 0.02,
                                "tests_passed": True,
                                "artifacts": {target: "def target():\n    return 42\n"}})
        if role == "tester":
            target = payload["plan"].get("target", "src/task.py")
            name = target.split("/")[-1]
            return _completion({"ok": True, "tokens": 100, "cost_usd": 0.01,
                                "tests_passed": True, "ran": True,
                                "artifacts": {f"tests/test_{name}": "def t():\n    assert True"}})
        if role == "security":
            return _completion({"ok": True, "tokens": 100, "cost_usd": 0.01,
                                "audit_ok": True,
                                "artifacts": {"SECURITY.md": "approved"}})
        return _completion({"ok": True, "tokens": 50, "cost_usd": 0.005,
                            "checks": {"tests_passed": True, "security_ok": True},
                            "reason": "all good", "reviewer": "verifier"})
    return transport


def _completion(data: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(data)}}]}


def test_llm_backend_full_factory_job_merges():
    with workspace(Path(".")) as tmp:
        backend = LLMFactoryBackend(base_url="http://stub", model="stub",
                                    transport=_stub_transport())
        factory = SoftwareFactory(root=tmp, backend=backend)
        report = _run(factory.run_job({"id": "llm-job", "desc": "model-driven"}))
        assert report.status == "merged"
        ws = Path(report.workspace)
        assert (ws / "src" / "llm-job.py").exists()
        assert (ws / "SECURITY.md").exists()


def test_llm_backend_fails_closed_on_bad_schema():
    with workspace(Path(".")) as tmp:
        def bad(body):
            return _completion({"ok": "yes please"})  # wrong type for ok
        backend = LLMFactoryBackend(base_url="http://stub", model="stub", transport=bad)
        factory = SoftwareFactory(root=tmp, backend=backend)
        report = _run(factory.run_job({"id": "bad", "desc": "x"}))
        assert report.status == "aborted"
        assert "schema invalid" in report.error or "malformed" in report.error


def test_llm_backend_fails_closed_on_transport_outage():
    with workspace(Path(".")) as tmp:
        def down(body):
            raise RuntimeError("provider down")
        backend = LLMFactoryBackend(base_url="http://stub", model="stub", transport=down)
        factory = SoftwareFactory(root=tmp, backend=backend)
        report = _run(factory.run_job({"id": "down", "desc": "x"}))
        assert report.status == "aborted"
        assert "LLM backend" in report.error


def test_llm_backend_strips_code_fences():
    with workspace(Path(".")) as tmp:
        def fenced(body):
            return _completion({"content": "```json\n" + json.dumps(
                {"ok": True, "tokens": 1, "cost_usd": 0.0,
                 "artifacts": {"a.txt": "hi"}}) + "\n```"})
        # simulate a model wrapping in fences by mutating the choice content
        def transport(body):
            resp = _stub_transport()(body)
            content = resp["choices"][0]["message"]["content"]
            resp["choices"][0]["message"]["content"] = "```json\n" + content + "\n```"
            return resp
        backend = LLMFactoryBackend(base_url="http://stub", model="stub", transport=transport)
        factory = SoftwareFactory(root=tmp, backend=backend)
        assert _run(factory.run_job({"id": "fence", "desc": "x"})).status == "merged"


def test_llm_backend_requires_implement_step_in_plan():
    with workspace(Path(".")) as tmp:
        def no_implement(body):
            return _completion({"ready": True, "steps": ["review"], "target": "x.py"})
        backend = LLMFactoryBackend(base_url="http://stub", model="stub",
                                    transport=no_implement)
        factory = SoftwareFactory(root=tmp, backend=backend)
        report = _run(factory.run_job({"id": "noplan", "desc": "x"}))
        assert report.status == "aborted"
        assert "plan schema invalid" in report.error
