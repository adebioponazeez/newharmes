"""Real LLM-backed agent backend (FactoryBackend seam, production adapter).

Posture:
  * speaks to any OpenAI-compatible /v1/chat/completions endpoint,
  * structured-JSON prompts per role (plan/execute/verify),
  * STRICTLY fail-closed: transport/parse/schema errors => FactoryError
    (the job aborts; a broken model backend cannot silently pass),
  * validated output shapes before returning to the factory,
  * API key read from env at call time (never stored or logged),
  * injectable `transport` for deterministic tests; otherwise urllib.

Defaults come from AG_LLM_BASE_URL / AG_LLM_MODEL / AG_LLM_API_KEY_ENV.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from factories.codegen.software_factory import FactoryBackend, FactoryError

TRANSPORT = Callable[[dict[str, Any]], dict[str, Any]]

PLAN_PROMPT = (
    "You are the manager agent in a software factory. Given an issue, produce "
    'JSON: {"ready": true, "summary": str, "steps": [str], "target": str}. '
    "The steps must contain 'implement'. Return ONLY JSON."
)
EXECUTE_PROMPTS = {
    "architect": (
        'You are the architect. Produce JSON: {"ok": true, "tokens": int, '
        '"cost_usd": float, "artifacts": {"design.md": str}}. Return ONLY JSON.'),
    "coder": (
        'You are the coder. Produce JSON: {"ok": true, "tokens": int, '
        '"cost_usd": float, "tests_passed": bool, '
        '"artifacts": {"<target>": "<source code>"}}. Return ONLY JSON.'),
    "tester": (
        'You are the tester. Produce JSON: {"ok": true, "tokens": int, '
        '"cost_usd": float, "tests_passed": bool, "ran": true, '
        '"artifacts": {"tests/<name>": str}}. Return ONLY JSON.'),
    "security": (
        'You are the security reviewer. Produce JSON: {"ok": true, "tokens": int, '
        '"cost_usd": float, "audit_ok": bool, "artifacts": {"SECURITY.md": str}}. '
        "Return ONLY JSON."),
}
VERIFY_PROMPT = (
    "You are the independent verifier. Review the result of all roles and produce "
    'JSON: {"ok": bool, "reviewer": "verifier", "checks": {str: bool}, '
    '"reason": str}. Return ONLY JSON.'
)


def _extract_json(text: str) -> dict[str, Any]:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1:
            raise FactoryError("model returned non-JSON output") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise FactoryError(f"model returned malformed JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise FactoryError("model output must be a JSON object")
    return data


class LLMFactoryBackend(FactoryBackend):
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key_env: str = "AG_LLM_API_KEY",
        timeout: float = 120.0,
        transport: TRANSPORT | None = None,
        temperature: float = 0.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("AG_LLM_BASE_URL", "")).rstrip("/")
        self.model = model or os.environ.get("AG_LLM_MODEL", "gpt-4o-mini")
        self.api_key_env = api_key_env
        self.timeout = timeout
        self.transport = transport
        self.temperature = temperature

    # -- FactoryBackend ------------------------------------------------------
    async def plan(self, issue: dict[str, Any]) -> dict[str, Any]:
        data = await self._chat("manager", PLAN_PROMPT, {"issue": issue})
        if not (isinstance(data.get("ready"), bool) and isinstance(data.get("steps"), list)
                and "implement" in data.get("steps", [])):
            raise FactoryError("plan schema invalid: ready/steps/implement required")
        data.setdefault("target", f"src/{issue.get('id', 'task')}.py")
        return data

    async def execute(self, role: str, plan: dict[str, Any],
                      workspace: Path) -> dict[str, Any]:
        if role not in EXECUTE_PROMPTS:
            raise FactoryError(f"unsupported role for LLM backend: {role}")
        data = await self._chat(role, EXECUTE_PROMPTS[role], {
            "role": role, "plan": plan, "workspace": str(workspace)})
        if not isinstance(data.get("ok"), bool):
            raise FactoryError(f"{role} schema invalid: ok required")
        artifacts = data.get("artifacts", {})
        if not isinstance(artifacts, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in artifacts.items()):
            raise FactoryError(f"{role} schema invalid: artifacts must be {str: str}")
        data["artifacts"] = artifacts
        data.setdefault("tokens", 0)
        data.setdefault("cost_usd", 0.0)
        if role in ("coder", "tester") and "tests_passed" not in data:
            data["tests_passed"] = bool(data.get("ok"))
        return data

    async def verify(self, plan: dict[str, Any],
                     results: dict[str, dict[str, Any]],
                     workspace: Path) -> dict[str, Any]:
        data = await self._chat("verifier", VERIFY_PROMPT, {
            "plan": plan,
            "results": {r: {k: v for k, v in res.items() if k != "artifacts"}
                        for r, res in results.items()},
            "workspace": str(workspace)})
        if not isinstance(data.get("ok"), bool):
            raise FactoryError("verify schema invalid: ok required")
        data.setdefault("reviewer", "verifier")
        data.setdefault("checks", {})
        data.setdefault("reason", "")
        return data

    # -- LLM call ------------------------------------------------------------
    async def _chat(self, role: str, system: str, user_data: dict[str, Any]) -> dict[str, Any]:
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user_data, separators=(",", ":"))},
            ],
        }
        try:
            if self.transport is not None:
                data = self.transport(body)
            else:
                data = await _async_post(self.base_url, body, self.api_key_env, self.timeout)
            content = data["choices"][0]["message"]["content"]
            return _extract_json(content)
        except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise FactoryError(f"LLM backend {role} responded malformed: "
                               f"{type(exc).__name__}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FactoryError(f"LLM backend {role} unreachable: "
                               f"{type(exc).__name__}") from exc
        except FactoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail-closed on anything
            raise FactoryError(f"LLM backend {role} failed: "
                               f"{type(exc).__name__}") from exc


async def _async_post(base_url: str, body: dict[str, Any],
                      api_key_env: str, timeout: float) -> dict[str, Any]:
    import asyncio
    return await asyncio.to_thread(_post, base_url, body, api_key_env, timeout)


def _post(base_url: str, body: dict[str, Any], api_key_env: str,
          timeout: float) -> dict[str, Any]:
    url = f"{base_url}/chat/completions"
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ.get(api_key_env, '')}"},
        method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))
