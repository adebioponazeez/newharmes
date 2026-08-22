"""Behavioral contracts with explicit pre/post conditions (SEMAP-inspired, DbC).

Conditions are declarative JSON structures resolved with a tiny path evaluator
(no eval, no code execution) so contracts are portable across languages and
can be pinned/hashed by the meta-protocol layer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "contains", "not_contains", "true")


class ContractError(ValueError):
    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__(f"contract violated: {violations}")


def resolve_path(state: dict[str, Any], path: str) -> Any:
    cur: Any = state
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(f"path not found: {path}")
    return cur


def evaluate(condition: dict[str, Any], state: dict[str, Any]) -> bool:
    op = condition["op"]
    path = condition.get("path")
    value = resolve_path(state, path) if path is not None else None

    if op == "true":
        return bool(resolve_path(state, condition["path"])) if path else bool(condition.get("value", True))
    expected = condition.get("value")
    if op == "eq":
        return value == expected
    if op == "ne":
        return value != expected
    if op == "gt":
        return value > expected
    if op == "gte":
        return value >= expected
    if op == "lt":
        return value < expected
    if op == "lte":
        return value <= expected
    if op == "contains":
        return expected in value
    if op == "not_contains":
        return expected not in value
    raise ContractError([f"unknown op: {op}"])


@dataclass(frozen=True)
class BehavioralContract:
    role: str
    preconditions: tuple[dict[str, Any], ...]
    postconditions: tuple[dict[str, Any], ...]
    version: str = "1.0"
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "preconditions": list(self.preconditions),
            "postconditions": list(self.postconditions),
            "version": self.version,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BehavioralContract":
        return cls(
            role=data["role"],
            preconditions=tuple(data["preconditions"]),
            postconditions=tuple(data["postconditions"]),
            version=data.get("version", "1.0"),
            description=data.get("description", ""),
        )


@dataclass(frozen=True)
class ContractReport:
    ok: bool
    role: str
    unmet_pre: list[str] = field(default_factory=list)
    unmet_post: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "role": self.role,
            "unmet_pre": self.unmet_pre,
            "unmet_post": self.unmet_post,
        }


def check_contract(contract: BehavioralContract, pre_state: dict[str, Any],
                   post_state: dict[str, Any]) -> ContractReport:
    unmet_pre = [
        _describe(c)
        for c in contract.preconditions
        if not _try_evaluate(c, pre_state)
    ]
    unmet_post = [
        _describe(c)
        for c in contract.postconditions
        if not _try_evaluate(c, post_state)
    ]
    return ContractReport(
        ok=not unmet_pre and not unmet_post,
        role=contract.role,
        unmet_pre=unmet_pre,
        unmet_post=unmet_post,
    )


def _try_evaluate(condition: dict[str, Any], state: dict[str, Any]) -> bool:
    try:
        return evaluate(condition, state)
    except (KeyError, TypeError, ValueError, ContractError):
        return False


def _describe(condition: dict[str, Any]) -> str:
    op = condition.get("op", "?")
    path = condition.get("path", "?")
    if op == "true":
        return f"{path} must be true"
    return f"{path} {op} {condition.get('value')!r}"
