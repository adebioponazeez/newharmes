"""External judge seam: deterministic RuleJudge + fail-closed HTTP LLM judge."""
from __future__ import annotations

import http.server
import json
import threading

from protocols.verification.http_judge import OpenAICompatibleJudge, RuleJudge


def _signals(checks=None, budget=None) -> dict:
    return {
        "verification": {"checks": checks or {
            "tests_passed": True, "security_ok": True, "tester_ran": True,
        }},
        "budget": budget or {"coder": {"cost_usd": 0.03}},
    }


def test_rule_judge_passes_clean_job():
    judge = RuleJudge()
    verdict = judge(_signals())
    assert verdict["approved"] is True
    assert verdict["kind"] == "rule"


def test_rule_judge_rejects_failing_checks():
    judge = RuleJudge()
    verdict = judge(_signals(checks={"tests_passed": False, "security_ok": True,
                                     "tester_ran": True}))
    assert verdict["approved"] is False
    assert "tests_passed" in verdict["reason"]


def test_rule_judge_enforces_cost_cap():
    judge = RuleJudge(max_cost_usd=0.01)
    verdict = judge(_signals(budget={"coder": {"cost_usd": 0.03}}))
    assert verdict["approved"] is False
    assert "cost" in verdict["reason"]


def test_http_judge_parses_approved_verdict():
    transport = lambda body: {"choices": [{"message": {"content":
        json.dumps({"approved": True, "reason": "all good"})}}]}
    judge = OpenAICompatibleJudge(base_url="http://fake", model="m", transport=transport)
    verdict = judge(_signals())
    assert verdict["approved"] is True
    assert verdict["reason"] == "all good"
    assert verdict["kind"] == "http"


def test_http_judge_parses_rejection():
    transport = lambda body: {"choices": [{"message": {"content":
        json.dumps({"approved": False, "reason": "tests failed"})}}]}
    judge = OpenAICompatibleJudge(base_url="http://fake", model="m", transport=transport)
    assert judge(_signals())["approved"] is False


def test_http_judge_fail_closed_on_bad_shape():
    transport = lambda body: {"choices": []}  # malformed
    judge = OpenAICompatibleJudge(base_url="http://fake", model="m", transport=transport)
    verdict = judge(_signals())
    assert verdict["approved"] is False
    assert "fail-closed" in verdict["reason"]


def test_http_judge_fail_closed_on_transport_error():
    judge = OpenAICompatibleJudge(base_url="http://127.0.0.1:1", model="m", timeout=0.2)
    verdict = judge(_signals())
    assert verdict["approved"] is False
    assert "fail-closed" in verdict["reason"]


def test_http_judge_real_request_against_fake_stub():
    """Full urllib path: fake OpenAI-compatible server in a thread."""
    responses = {"/v1/chat/completions": {
        "choices": [{"message": {"content": json.dumps(
            {"approved": True, "reason": "from stub server"})}}]}}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            assert b"Bearer test-key" in (self.headers.get("Authorization", "") or "").encode()
            payload = json.loads(body)
            assert payload["model"] == "stub-model"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(responses[self.path]).encode())

        def log_message(self, fmt, *args):  # noqa: N802
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        import os
        os.environ["AG_JUDGE_API_KEY"] = "test-key"
        judge = OpenAICompatibleJudge(
            base_url=f"http://127.0.0.1:{server.server_address[1]}/v1",
            model="stub-model")
        verdict = judge(_signals())
        assert verdict["approved"] is True
        assert verdict["reason"] == "from stub server"
    finally:
        server.shutdown()
        server.server_close()
