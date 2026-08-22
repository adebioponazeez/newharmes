"""Executable scaling model: the throughput answer is computed, not asserted."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.scaling_model import (
    GITHUB_RATE_LIMIT_PER_HR,
    GLOBAL_HARD_CAP_PR_PER_S,
    OBSERVED_GLOBAL_PR_PER_S,
    REQUESTS_PER_PR,
    SECONDS_MONTH,
    SCENARIOS,
    trillion_check,
)

ROOT = Path(__file__).resolve().parent.parent


def test_single_org_is_api_bound():
    r = SCENARIOS["single-org"].solve()
    assert r["bottleneck"] == "api_cap"
    # 5,000 req/h / 6 req-per-PR / 3600 = 0.2315 PR/s per org
    expected = (GITHUB_RATE_LIMIT_PER_HR / REQUESTS_PER_PR / 3600.0)
    # capacities are rounded to 4 dp for display; compare within that
    assert abs(r["capacities_pr_per_s"]["api_cap"] - expected) < 1e-3
    assert round(r["throughput_pr_per_s"], 4) == round(expected * 0.95, 4)


def test_fifty_org_scales_linearly_and_stays_api_bound():
    r = SCENARIOS["fifty-org"].solve()
    single = SCENARIOS["single-org"].solve()
    # 50 orgs => ~50x the api cap (rounded display tolerance)
    assert abs(r["capacities_pr_per_s"]["api_cap"]
               - 50 * single["capacities_pr_per_s"]["api_cap"]) < 1e-3
    assert r["bottleneck"] == "api_cap"
    assert r["throughput_pr_per_s"] > 10  # ~11.0 PR/s
    assert r["throughput_pr_per_month"] > 25_000_000  # > current ecosystem rate


def test_platform_scenario_hits_api_ceiling_before_platform_cap():
    r = SCENARIOS["platform"].solve()
    # 10,000 orgs -> ~2,300 PR/s from the API limit (below the generous 100k cap)
    assert r["bottleneck"] == "api_cap"
    assert r["capacities_pr_per_s"]["api_cap"] > 1_000
    assert r["capacities_pr_per_s"]["global_cap"] == GLOBAL_HARD_CAP_PR_PER_S
    assert r["observed_global_reference_pr_per_s"] == OBSERVED_GLOBAL_PR_PER_S


def test_global_scenario_bounded_by_platform_hard_cap():
    r = SCENARIOS["global"].solve()
    # 1M orgs would exceed the theoretical aggregate bound -> global_cap binds
    assert r["bottleneck"] == "global_cap"
    assert r["throughput_pr_per_s"] == GLOBAL_HARD_CAP_PR_PER_S * 0.95


def test_trillion_check_is_infeasible_with_reason():
    t = trillion_check()
    assert t["feasible"] is False
    assert t["target_pr_per_month"] == 17_000_000 * 10**12
    # required orgs must be astronomically large; the reason names the ceiling
    assert float(t["required_github_orgs"]) > 1e12
    assert "GitHub credentials" in t["reason"]
    assert "platform" in t["reason"]


def test_cli_runs_and_prints_json():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "scaling_model.py"),
                        "--scenario", "single-org", "--json"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    import json
    data = json.loads(r.stdout)
    assert data["bottleneck"] == "api_cap"
    assert set(data["capacities_pr_per_s"]) == {
        "agent_cap", "verifier_cap", "api_cap", "global_cap"}


def test_model_sanity_bounds():
    for scenario in SCENARIOS.values():
        r = scenario.solve()
        for value in r["capacities_pr_per_s"].values():
            assert value >= 0
        assert 0 <= r["throughput_pr_per_s"] <= 1e6
        assert r["merge_rate"] == 0.95
        assert r["throughput_pr_per_s"] <= min(
            r["capacities_pr_per_s"].values()) + 1e-9


def test_trillion_vs_realistic_growth():
    """The model proves a reachable path: single-org -> 50-org -> 10k-orgs.

    Throughput goes ~0.22 -> ~11 -> ~2,300 PR/s (each 50x and 200x); the only
    way to reach 1e19 PR/month is a number of credentials that exceeds any
    real GitHub topology, which is flagged infeasible.
    """
    s, f, p = (SCENARIOS[k].solve() for k in ("single-org", "fifty-org", "platform"))
    assert p["throughput_pr_per_s"] > 100 * s["throughput_pr_per_s"]
    assert f["throughput_pr_per_s"] > 10 * s["throughput_pr_per_s"]
    assert trillion_check()["feasible"] is False
