"""Independent judges, consensus and drift monitoring (verification layer).

Grounded on the consensus-judge + defense-in-depth pattern that recent
multi-agent OS artifacts (Qualixar OS, AgentAssert) describe.  Honest scope:
the *metrics* of those artifacts are self-reported and excluded; here we
implement the *machinery* -- majority consensus, JSD distributional drift,
and a Goodhart-style signal detector -- as deterministic, testable code.  A
judge is a pure function `(job_signals) -> verdict`, so an external LLM,
human reviewer or rule engine can be dropped in at the same seam.

Signals fed to judges:
  checks           verifier check booleans (from the factory)
  success_rate     historical job success rate (0..1)
  cost_usd, tokens per job
  knowledge_delta  number of NEW knowledge entries contributed by the run
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

JUDGE = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class JudgeVerdict:
    approved: bool
    reason: str
    votes: dict[str, bool] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"approved": self.approved, "reason": self.reason,
                "votes": self.votes, "reasons": self.reasons}


# -- consensus ----------------------------------------------------------------
def consensus_judge(judges: list[tuple[str, JUDGE]], quorum_ratio: float = 0.6,
                    min_judges: int = 1) -> JUDGE:
    def _judge(signals: dict[str, Any]) -> dict[str, Any]:
        if len(judges) < min_judges:
            return JudgeVerdict(False, "insufficient judges", {}).to_dict()
        votes: dict[str, bool] = {}
        reasons: dict[str, str] = {}
        for name, judge in judges:
            try:
                outcome = judge(signals)
            except Exception as exc:  # noqa: BLE001 - a judge cannot crash the pipeline
                votes[name] = False
                reasons[name] = f"exception: {exc}"
                continue
            votes[name] = bool(outcome.get("approved", False))
            reasons[name] = str(outcome.get("reason", ""))
        quorum = max(1, math.ceil(len(judges) * quorum_ratio))
        approved = sum(1 for v in votes.values() if v) >= quorum
        return JudgeVerdict(
            approved=approved,
            reason=("consensus met" if approved else "consensus not met") +
                   f" ({sum(votes.values())}/{len(votes)}); " + "; ".join(
                       f"{k}={v}" for k, v in votes.items()),
            votes=votes,
            reasons=reasons,
        ).to_dict()

    return _judge


# -- distributional drift (JSD between reference and observed distributions) ---
def jsd(p: dict[Any, float], q: dict[Any, float]) -> float:
    """Jensen-Shannon divergence between two probability dicts (0..1)."""
    keys = set(p) | set(q)
    p_total = sum(p.values()) or 1.0
    q_total = sum(q.values()) or 1.0
    m: dict[Any, float] = {}
    for k in keys:
        pp = p.get(k, 0.0) / p_total
        qq = q.get(k, 0.0) / q_total
        m[k] = 0.5 * (pp + qq)
    total = 0.0
    for k in keys:
        pp = p.get(k, 0.0) / p_total
        qq = q.get(k, 0.0) / q_total
        if pp > 0:
            total += 0.5 * pp * math.log(2 * pp / (pp + qq + 1e-12))
        if qq > 0:
            total += 0.5 * qq * math.log(2 * qq / (pp + qq + 1e-12))
    return total / math.log(2) if total > 0 else 0.0


class DriftMonitor:
    """Flags when the observed pass/fail distribution drifts from reference.

    Reference distribution is learned from the first `warmup` jobs; after that
    every window is compared with itself against the reference.  Deterministic,
    no ML.
    """

    def __init__(self, threshold: float = 0.02, window: int = 50) -> None:
        self.threshold = threshold
        self.window = window
        self._history: list[dict[str, Any]] = []

    def observe(self, signals: dict[str, Any]) -> dict[str, Any]:
        self._history.append(signals)
        if len(self._history) < self.window:
            return {"drift_detected": False, "jsd": 0.0, "reason": "warming up"}
        reference = self._distribution(self._history[: self.window])
        observed = self._distribution(self._history[-self.window:])
        score = jsd(reference, observed)
        return {"drift_detected": score > self.threshold,
                "jsd": round(score, 4),
                "threshold": self.threshold,
                "reason": "distributional drift beyond threshold" if score > self.threshold
                          else "within threshold"}

    @staticmethod
    def _distribution(records: list[dict[str, Any]]) -> dict[bool, float]:
        states = Counter(bool(r.get("success", False)) for r in records)
        return {True: states[True], False: states[False]} if states else {True: 0.0, False: 0.0}


# -- Goodhart-style signal ----------------------------------------------------
class GoodhartDetector:
    """Flags suspicious 'improvement' without supporting evidence.

    Signals: success rate jumped > max_jump since the previous job, but the
    knowledge base gained no new entries -> plausible metric gaming or
    overfitting to the check.  Every flag is a warning, not an accusation.
    """

    def __init__(self, max_success_jump: float = 0.25) -> None:
        self.max_success_jump = max_success_jump
        self._prev_rate: float | None = None

    def observe(self, signals: dict[str, Any]) -> dict[str, Any]:
        rate = float(signals.get("success_rate", 0.0))
        knowledge_delta = int(signals.get("knowledge_delta", 0))
        prev = self._prev_rate
        self._prev_rate = rate
        if prev is None:
            return {"suspicious": False, "reason": "no baseline"}
        jump = rate - prev
        suspicious = jump > self.max_success_jump and knowledge_delta < 1
        return {"suspicious": suspicious,
                "reason": (f"success rate jumped {jump:+.2f} with no new knowledge"
                           if suspicious else "no Goodhart signal")}
