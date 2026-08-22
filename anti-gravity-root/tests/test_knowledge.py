"""L7 validation: knowledge-centric self-improvement store."""
from __future__ import annotations

import tempfile
from pathlib import Path

from engine.knowledge import KnowledgeStore


def _store(tmp: Path) -> KnowledgeStore:
    return KnowledgeStore(path=tmp / "kb.jsonl", now_fn=lambda: 1_000_000.0)


def test_record_dedup():
    with tempfile.TemporaryDirectory() as d:
        k = _store(Path(d))
        a = k.record(source="repo", text="stateful durable execution scales", domain="orch")
        b = k.record(source="repo", text="stateful   durable execution scales", domain="orch")
        assert a.entry_id == b.entry_id
        assert k.stats()["entries"] == 1
        assert k.path.exists()


def test_search_ranks_relevant_entries():
    with tempfile.TemporaryDirectory() as d:
        k = _store(Path(d))
        k.record(source="langgraph", text="stateful durable execution graphs", domain="orch")
        k.record(source="crewai", text="role-based crews for content writing", domain="orch")
        hits = k.search("stateful durable execution")
        assert hits[0].source == "langgraph"
        assert k.search("zzz nonsense words query") == []


def test_domain_filter():
    with tempfile.TemporaryDirectory() as d:
        k = _store(Path(d))
        k.record(source="a", text="protocols and contracts", domain="protocols")
        assert k.search("protocols", domain="protocols")
        assert k.search("protocols", domain="other") == []


def test_prune_keeps_highest_value():
    with tempfile.TemporaryDirectory() as d:
        k = _store(Path(d))
        for i in range(10):
            k.record(source=f"s{i}", text=f"evidence {i}", score=float(i))
        removed = k.prune(max_entries=3)
        assert removed == 7
        assert k.stats()["entries"] == 3
        scores = sorted(e.score for e in k._entries.values())
        assert scores == [7.0, 8.0, 9.0]


def test_export_import_roundtrip_and_persistence():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d)
        k = _store(path)
        k.record(source="lit", text="bounded recursion is safer", domain="rsi", tags=("bounded",))
        data = k.export()
        k2 = KnowledgeStore(path=path / "kb.jsonl", now_fn=lambda: 1_000_000.0)
        assert k2.stats()["entries"] == 1
        assert k2.search("bounded recursion")[0].tags == ("bounded",)
        k3 = KnowledgeStore(now_fn=lambda: 1_000_000.0)
        k3.import_(data)
        assert k3.stats()["entries"] == 1
        assert k3.export() == data
