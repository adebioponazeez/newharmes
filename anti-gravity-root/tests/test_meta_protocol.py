"""L4 validation: knowledge-centric evolution, deterministic distill, replay."""
from __future__ import annotations

from protocols.meta.meta_protocol import MetaProtocol
from protocols.verification.contracts import BehavioralContract


def _proto() -> MetaProtocol:
    mp = MetaProtocol()
    mp.register_contract("coder", BehavioralContract(
        role="coder", preconditions=(), postconditions=({"op": "eq", "path": "ok", "value": True},)))
    return mp


def test_register_and_evolve_bump_version():
    mp = _proto()
    v1 = mp.version
    mp.evolve({"success": True, "source": "repo:langgraph", "observation": "stateful graphs scale"})
    assert mp.version == v1 + 1
    assert len(mp.knowledge_base) == 1


def test_distill_is_deterministic_and_pins_content():
    mp = _proto()
    mp.evolve({"success": True, "source": "x"})
    first = mp.distill()
    mp.evolve({"success": False, "source": "y", "observation": "budget miss"})
    assert mp.version == first_version_plus_one(mp)
    second = mp.distill()
    assert second.hash != first.hash
    assert len(second.hash) == 16

    # byte-identical replay
    mp2 = MetaProtocol()
    mp2.register_contract("coder", BehavioralContract(
        role="coder", preconditions=(), postconditions=({"op": "eq", "path": "ok", "value": True},)))
    assert mp2.distill().hash != second.hash  # fewer insights => different hash

    mp3 = MetaProtocol()
    mp3.import_blueprint(mp.export_blueprint())
    assert mp3.distill().hash == second.hash


def first_version_plus_one(mp: MetaProtocol) -> int:
    # helper to keep the contract "version is monotonic" explicit
    assert mp.version == 3  # 1 register + 2 evolve (second distill doesn't bump)
    return mp.version


def test_export_import_roundtrip():
    mp = _proto()
    mp.evolve({"success": True, "source": "crewai", "observation": "role separation works"})
    data = mp.export_blueprint()
    assert data["knowledge_count"] == 1
    restored = MetaProtocol()
    restored.import_blueprint(data)
    assert restored.distill().hash == data["hash"]
    assert restored.contracts["coder"].role == "coder"


def test_contract_role_mismatch_rejected():
    mp = MetaProtocol()
    try:
        mp.register_contract("coder", BehavioralContract(
            role="tester", preconditions=(), postconditions=()))
        raise AssertionError("should have raised")
    except ValueError:
        pass
