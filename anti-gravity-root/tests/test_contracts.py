"""L4 validation: behavioral contracts, pre/post conditions, no-eval evaluator."""
from __future__ import annotations

from protocols.verification.contracts import (
    BehavioralContract,
    ContractError,
    check_contract,
    evaluate,
    resolve_path,
)


def test_resolve_nested_paths():
    state = {"plan": {"steps": ["design", "implement"]}, "meta": [1, 2, 3]}
    assert resolve_path(state, "plan.steps.0") == "design"
    assert resolve_path(state, "meta.2") == 3


def test_ops_work_without_eval():
    assert evaluate({"op": "gt", "path": "n", "value": 3}, {"n": 5})
    assert evaluate({"op": "gte", "path": "n", "value": 5}, {"n": 5})
    assert evaluate({"op": "contains", "path": "steps", "value": "test"}, {"steps": ["test"]})
    assert evaluate({"op": "not_contains", "path": "steps", "value": "x"}, {"steps": ["test"]})
    assert not evaluate({"op": "not_contains", "path": "steps", "value": "test"}, {"steps": ["test"]})
    assert evaluate({"op": "true", "path": "ready"}, {"ready": True})


def test_missing_path_is_condition_failure_not_crash():
    contract = BehavioralContract(
        role="x",
        preconditions=({"op": "true", "path": "does.not.exist"},),
        postconditions=(),
    )
    report = check_contract(contract, {}, {})
    assert not report.ok
    assert len(report.unmet_pre) == 1


def test_pre_post_report():
    contract = BehavioralContract(
        role="coder",
        preconditions=({"op": "eq", "path": "state.ready", "value": True},),
        postconditions=({"op": "eq", "path": "result.ok", "value": True},),
    )
    ok = check_contract(contract, {"state": {"ready": True}}, {"result": {"ok": True}})
    assert ok.ok
    bad = check_contract(contract, {"state": {"ready": True}}, {"result": {"ok": False}})
    assert not bad.ok
    assert bad.unmet_post == ["result.ok eq True"]


def test_contract_roundtrip():
    contract = BehavioralContract(
        role="r",
        preconditions=(),
        postconditions=({"op": "eq", "path": "x", "value": 1},),
    )
    assert BehavioralContract.from_dict(contract.to_dict()) == contract
