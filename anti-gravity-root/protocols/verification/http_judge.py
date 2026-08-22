"""External judges for the SoftwareFactory seam: rules (offline) + HTTP (live LLM).

RuleJudge    deterministic offline reference judge -- exercises the same seam
             as a model with zero network, so CI is fully deterministic.

OpenAICompatibleJudge  posts job signals to an OpenAI-compatible
             /v1/chat/completions endpoint and parses a JSON verdict.  It is
             STRICTLY fail-closed: any transport/parse failure returns
             approved=False with a reason (a judge outage must stop merges,
             not bypass them).  API keys are read from the environment at
             call time and never logged or stored.

Same contract as every judge: __call__(signals) -> {"approved", "reason"...}.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

SYSTEM_PROMPT = (
    "You are an independent verification judge for an agent factory. "
    "You receive job signals (verification checks, budget, knowledge delta). "
    "Return ONLY a JSON object: {\"approved\": true|false, \"reason\": \"...\"}. "
    "Approve only if the verification checks all pass and nothing looks gamed."
)

TRANSPORT = Callable[[dict[str, Any]], dict[str, Any]]


class RuleJudge:
    """Deterministic offline judge (reference implementation of the seam)."""

    def __init__(self, require_checks: tuple[str, ...] = ("tests_passed", "security_ok"),
                 require_tester: bool = True, max_cost_usd: float | None = None) -> None:
        self.require_checks = require_checks
        self.require_tester = require_tester
        self.max_cost_usd = max_cost_usd

    def __call__(self, signals: dict[str, Any]) -> dict[str, Any]:
        verification = signals.get("verification", {})
        checks = verification.get("checks", {})
        failures = [name for name in self.require_checks if not checks.get(name)]
        if self.require_tester and not checks.get("tester_ran"):
            failures.append("tester_ran")
        budget = signals.get("budget", {})
        cost = sum(float(v.get("cost_usd", 0.0)) for v in budget.values()) \
            if isinstance(budget, dict) else 0.0
        if self.max_cost_usd is not None and cost > self.max_cost_usd:
            failures.append(f"cost ${cost:.2f} > ${self.max_cost_usd:.2f}")
        approved = not failures
        return {"approved": approved,
                "reason": "all rule checks passed" if approved
                          else f"rule checks failed: {', '.join(failures)}",
                "kind": "rule"}


class OpenAICompatibleJudge:
    """Live LLM judge over an OpenAI-compatible API (fail-closed)."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key_env: str = "AG_JUDGE_API_KEY",
        timeout: float = 30.0,
        transport: TRANSPORT | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("AG_JUDGE_BASE_URL", "")).rstrip("/")
        self.model = model or os.environ.get("AG_JUDGE_MODEL", "gpt-4o-mini")
        self.api_key_env = api_key_env
        self.timeout = timeout
        self.transport = transport

    def __call__(self, signals: dict[str, Any]) -> dict[str, Any]:
        body = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(signals)},
            ],
        }
        try:
            data = self.transport(body) if self.transport else self._post(body)
            content = data["choices"][0]["message"]["content"]
            verdict = json.loads(content)
            approved = bool(verdict.get("approved", False))
            return {
                "approved": approved,
                "reason": str(verdict.get("reason", "")),
                "model": self.model,
                "kind": "http",
            }
        except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            return self._fail(f"verdict shape invalid: {type(exc).__name__}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return self._fail(f"transport unavailable: {type(exc).__name__}")
        except Exception as exc:  # noqa: BLE001 - fail-closed on anything
            return self._fail(f"unexpected judge failure: {type(exc).__name__}")

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {os.environ.get(self.api_key_env, '')}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    @staticmethod
    def _fail(reason: str) -> dict[str, Any]:
        return {"approved": False, "reason": f"judge fail-closed: {reason}",
                "kind": "http", "model": None}
