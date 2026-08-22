"""Vector-search seam: deterministic hashing vectorizer + cosine ranking."""
from __future__ import annotations

import tempfile
from pathlib import Path

from engine.knowledge import KnowledgeStore
from engine.vectors import HashingVectorizer, cosine


def test_embed_is_deterministic_and_normalized():
    v = HashingVectorizer(dim=128, ngram=3)
    a = v.embed("stateful durable execution graphs")
    b = v.embed("stateful durable execution graphs")
    assert a == b
    assert abs(sum(x * x for x in a) - 1.0) < 1e-6
    assert abs(cosine(a, a) - 1.0) < 1e-9


def test_similar_text_scores_higher_than_unrelated():
    v = HashingVectorizer()
    sim_related = v.similarity("stateful durable execution pipeline",
                               "durable stateful execution graphs")
    sim_unrelated = v.similarity("stateful durable execution pipeline",
                                 "purple elephants dance at noon")
    assert sim_related > sim_unrelated
    assert sim_related > 0.1


def test_knowledge_search_vector_ranks_relevant():
    with tempfile.TemporaryDirectory() as d:
        k = KnowledgeStore(path=Path(d) / "kb.jsonl", vectorizer=HashingVectorizer())
        k.record(source="langgraph", text="stateful durable execution graphs", domain="orch")
        k.record(source="crewai", text="role-based crews for content writing", domain="orch")
        hits = k.search_vector("durable stateful execution")
        assert hits[0].source == "langgraph"
        # domain filter still applies
        assert k.search_vector("execution", domain="other") == []


def test_vector_and_keyword_searches_agree_on_basics():
    with tempfile.TemporaryDirectory() as d:
        k = KnowledgeStore(path=Path(d) / "kb.jsonl", vectorizer=HashingVectorizer())
        k.record(source="mcp", text="JSON-RPC tool calling transport", domain="protocols")
        assert k.search_vector("JSON-RPC transport")[0].source == "mcp"
        assert k.search("JSON-RPC transport")[0].source == "mcp"


def test_no_vectorizer_falls_back_to_keyword():
    with tempfile.TemporaryDirectory() as d:
        k = KnowledgeStore(path=Path(d) / "kb.jsonl")  # no vectorizer
        k.record(source="a2a", text="agent cards task artifacts", domain="protocols")
        assert k.search_vector("agent cards")[0].source == "a2a"
