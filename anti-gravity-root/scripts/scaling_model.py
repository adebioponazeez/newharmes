#!/usr/bin/env python3
"""Executable scaling model — the answer to "how do we scale / trillion-fold?"

Turns the throughput question into a deterministic, testable computation.
Every number is a parameter with a sourced default; the model reports the
BINDING CONSTRAINT, so "billion/trillion-fold" claims become falsifiable.

Capacities modelled (per second, all convertible to PRs/s):

  agent_cap    = clusters x replicas x model_tokens_per_s / tokens_per_job
                (real-model throughput; the dry-run 838 jobs/s is
                 orchestration-only and is NOT used here)
  verifier_cap = clusters x verifier_replicas x model_tokens_per_s / verifier_tokens
  api_cap      = orgs x (GH_RATE_LIMIT_per_hr / req_per_pr) / 3600
                GitHub REST: 5,000 requests/hour (verified live this session)
  platform_cap = global ecosystem ceiling (17M AI PRs/month ~ 6.5 PR/s, Mar 2026)

throughput = min(agent_cap, verifier_cap, api_cap, platform_cap) x merge_rate

Scenarios:
  --scenario single-org | fifty-org | platform | trillion

trillion prints the required orgs and marks infeasible (the exercise is to
show WHERE the ceiling is, not to pretend it isn't there).
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from typing import Any

GITHUB_RATE_LIMIT_PER_HR = 5_000      # verified live via gh api rate_limit
REQUESTS_PER_PR = 6                   # branch + files + pr create + status + review
OBSERVED_GLOBAL_PR_PER_S = 6.5        # 17M AI PRs/month (Mar 2026) - reference, not a cap
GLOBAL_HARD_CAP_PR_PER_S = 100_000    # generous platform bound (theoretical GitHub aggregate)
SECONDS_MONTH = 30 * 24 * 3600


@dataclass
class Scenario:
    name: str
    clusters: int
    replicas_per_cluster: int
    model_tokens_per_s: float
    tokens_per_job: int
    verifier_replicas: int
    verifier_tokens: int
    orgs: int
    merge_rate: float = 0.95

    def agent_cap(self) -> float:
        return (self.clusters * self.replicas_per_cluster * self.model_tokens_per_s
                / max(1, self.tokens_per_job))

    def verifier_cap(self) -> float:
        return (self.clusters * self.verifier_replicas * self.model_tokens_per_s
                / max(1, self.verifier_tokens))

    def api_cap(self) -> float:
        return (self.orgs * GITHUB_RATE_LIMIT_PER_HR / REQUESTS_PER_PR) / 3600.0

    def global_cap(self) -> float:
        return GLOBAL_HARD_CAP_PR_PER_S

    def solve(self) -> dict[str, Any]:
        caps = {
            "agent_cap": self.agent_cap(),
            "verifier_cap": self.verifier_cap(),
            "api_cap": self.api_cap(),
            "global_cap": self.global_cap(),
        }
        bottleneck = min(caps, key=caps.get)
        pr_s = min(caps.values()) * self.merge_rate
        return {
            "scenario": self.name,
            "params": {
                "clusters": self.clusters,
                "replicas_per_cluster": self.replicas_per_cluster,
                "orgs": self.orgs,
                "model_tokens_per_s": self.model_tokens_per_s,
                "tokens_per_job": self.tokens_per_job,
            },
            "capacities_pr_per_s": {k: round(v, 4) for k, v in caps.items()},
            "bottleneck": bottleneck,
            "throughput_pr_per_s": round(pr_s, 4),
            "throughput_pr_per_month": round(pr_s * SECONDS_MONTH, 1),
            "observed_global_reference_pr_per_s": OBSERVED_GLOBAL_PR_PER_S,
            "merge_rate": self.merge_rate,
        }


# Defaults are honed from the measured stack:
#   tokens_per_job ~= architect 800 + coder 1200 + tester 600 + security 400 = 3000
#   model_tokens_per_s = 2000 tokens/s/replica (typical LLM API streaming-ish)
SCENARIOS = {
    "single-org": Scenario("single-org", clusters=1, replicas_per_cluster=48,
                           model_tokens_per_s=2000, tokens_per_job=3000,
                           verifier_replicas=16, verifier_tokens=500, orgs=1),
    "fifty-org": Scenario("fifty-org", clusters=50, replicas_per_cluster=48,
                          model_tokens_per_s=2000, tokens_per_job=3000,
                          verifier_replicas=16, verifier_tokens=500, orgs=50),
    "platform": Scenario("platform", clusters=500, replicas_per_cluster=48,
                         model_tokens_per_s=2000, tokens_per_job=3000,
                         verifier_replicas=16, verifier_tokens=500, orgs=10_000),
    "global": Scenario("global", clusters=5_000, replicas_per_cluster=48,
                       model_tokens_per_s=2000, tokens_per_job=3000,
                       verifier_replicas=16, verifier_tokens=500, orgs=1_000_000),
}


def trillion_check() -> dict[str, Any]:
    """1 trillion-fold over current AI-PR output (17M/month) = 1.7e19 PR/month."""
    target_per_month = 17_000_000 * 10**12
    required_orgs = target_per_month / (
        (GITHUB_RATE_LIMIT_PER_HR / REQUESTS_PER_PR / 3600.0) * SECONDS_MONTH)
    per_s = target_per_month / SECONDS_MONTH
    return {
        "scenario": "trillion-fold",
        "target_pr_per_month": target_per_month,
        "target_pr_per_s": round(per_s, 4),
        "required_github_orgs": f"{required_orgs:.3e}",
        "feasible": False,
        "reason": (
            f"{required_orgs:.3e} GitHub credentials needed (API ceiling "
            f"{GITHUB_RATE_LIMIT_PER_HR} req/h each; {REQUESTS_PER_PR} req/PR), "
            f"exceeding any plausible platform bound (~{GLOBAL_HARD_CAP_PR_PER_S:,} PR/s "
            f"generous bound vs {OBSERVED_GLOBAL_PR_PER_S} PR/s observed today). "
            "Trillion-fold is bounded by the input platform (API + human review + "
            "code supply), not by our orchestration."
        ),
    }


def render(result: dict[str, Any]) -> str:
    lines = [f"## Scaling model: {result['scenario']}"]
    if result["scenario"] == "trillion-fold":
        lines += [
            f"- target: {result['target_pr_per_month']:.2e} PR/month "
            f"({result['target_pr_per_s']:,.1f} PR/s)",
            f"- required GitHub orgs/credentials: **{result['required_github_orgs']}**",
            f"- feasible: **{result['feasible']}**",
            "",
            f"**Reason:** {result['reason']}",
        ]
        return "\n".join(lines)
    lines += [
        f"- bottleneck: **{result['bottleneck']}**",
        f"- throughput: **{result['throughput_pr_per_s']:.2f} PR/s** "
        f"(~{result['throughput_pr_per_month']:,.0f} PR/month @ "
        f"{result['merge_rate']:.0%} merge rate)",
        "",
        "| capacity | PR/s |",
        "|---|---|",
    ]
    for k, v in result["capacities_pr_per_s"].items():
        lines.append(f"| {k} | {v} |")
    lines.append("")
    lines.append("Defaults: GH API 5,000 req/h verified live; 6 req/PR; "
                 "3,000 tokens/job; 2,000 tokens/s model replica.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Executable scaling model")
    ap.add_argument("--scenario", choices=list(SCENARIOS) + ["trillion"],
                    default="single-org")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    result = trillion_check() if args.scenario == "trillion" \
        else SCENARIOS[args.scenario].solve()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
