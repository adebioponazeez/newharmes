"""Verification layer: consensus judges, JSD drift, Goodhart signal, factory hook."""
from __future__ import annotations

import asyncio
from pathlib import Path

from _util import workspace
from factories.codegen.software_factory import DryRunBackend, SoftwareFactory
from protocols.verification.judges import (
    DriftMonitor,
    GoodhartDetector,
    consensus_judge,
    jsd,
)


def _run(coro):
    return asyncio.run(coro)


def test_jsd_symmetry_and_bounds():
    a = {True: 60, False: 40}
    b = {True: 40, False: 60}
    assert abs(jsd(a, b) - jsd(b, a)) < 1e-9
    assert 0 <= jsd(a, b) <= 1
    assert jsd(a, a) == 0.0
    assert jsd({True: 100}, {False: 100}) > 0


def test_consensus_majority():
    judges = [
        ("tech", lambda s: {"approved": True}),
        ("sec", lambda s: {"approved": True}),
        ("cost", lambda s: {"approved": False}),
    ]
    judge = consensus_judge(judges, quorum_ratio=0.5)
    verdict = judge({"signals": {}})
    assert verdict["approved"] is True
    assert verdict["votes"] == {"tech": True, "sec": True, "cost": False}


def test_consensus_fail_on_majority_reject():
    judges = [
        ("a", lambda s: {"approved": False}),
        ("b", lambda s: {"approved": False}),
        ("c", lambda s: {"approved": True}),
    ]
    verdict = consensus_judge(judges, quorum_ratio=0.6)({})
    assert verdict["approved"] is False


def test_judge_exception_counts_as_reject():
    def bad(signals):
        raise RuntimeError("judge down")

    # Unanimous quorum: the failing judge must be counted as a reject.
    verdict = consensus_judge([("a", bad), ("b", lambda s: {"approved": True})],
                              quorum_ratio=1.0)({})
    assert verdict["approved"] is False
    assert "exception" in verdict["reasons"]["a"]
    assert verdict["votes"] == {"a": False, "b": True}


def test_drift_monitor_warmup_then_detection():
    mon = DriftMonitor(threshold=0.02, window=10)
    assert mon.observe({"success": True})["reason"] == "warming up"
    base = {"success": True}
    # steady state: all success
    for _ in range(12):
        assert mon.observe(base)["drift_detected"] is False
    # sudden regime change: all failures for a full window
    for _ in range(10):
        result = mon.observe({"success": False})
    assert result["drift_detected"] is True
    assert result["jsd"] > 0.02


def test_goodhart_detector_flags_jump_without_knowledge():
    det = GoodhartDetector(max_success_jump=0.25)
    det.observe({"success_rate": 0.5, "knowledge_delta": 5})
    assert det.observe({"success_rate": 0.9, "knowledge_delta": 0})["suspicious"] is True
    # with new knowledge the same jump is not flagged
    det2 = GoodhartDetector(max_success_jump=0.25)
    det2.observe({"success_rate": 0.5, "knowledge_delta": 0})
    assert det2.observe({"success_rate": 0.9, "knowledge_delta": 3})["suspicious"] is False


def test_factory_external_judge_blocks_merge():
    with workspace(Path(".")) as tmp:
        judge = lambda signals: {"approved": False, "reason": "external review failed",
                                 "votes": {"ext": False}}
        factory = SoftwareFactory(root=tmp, backend=DryRunBackend(), judge=judge)
        report = _run(factory.run_job({"id": "judged", "desc": "x"}))
        assert report.status == "verification_failed"
        assert report.verification["judge"]["approved"] is False
        assert report.verification["judge"]["votes"] == {"ext": False}


def test_factory_external_judge_approve_merges():
    with workspace(Path(".")) as tmp:
        judge = lambda signals: {"approved": True, "reason": "external review passed"}
        factory = SoftwareFactory(root=tmp, backend=DryRunBackend(), judge=judge)
        report = _run(factory.run_job({"id": "judged-ok", "desc": "x"}))
        assert report.status == "merged"
        assert report.verification["judge"]["approved"] is True


def test_factory_consensus_judge_hook():
    with workspace(Path(".")) as tmp:
        cons = consensus_judge([
            ("tech", lambda s: {"approved": True}),
            ("sec", lambda s: {"approved": True}),
        ], quorum_ratio=1.0)
        factory = SoftwareFactory(root=tmp, backend=DryRunBackend(), judge=cons)
        report = _run(factory.run_job({"id": "cons", "desc": "x"}))
        assert report.status == "merged"
        assert report.verification["judge"]["votes"] == {"tech": True, "sec": True}
