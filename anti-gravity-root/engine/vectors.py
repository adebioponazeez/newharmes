"""Deterministic hashing vectorizer + cosine similarity (stdlib only).

A real vector-search seam for the knowledge store: `HashingVectorizer` maps
token character n-grams into a fixed-dimension sparse vector via BLAKE2b (no
ML, no external deps, fully reproducible), and `cosine()` scores similarity.
Swap it for sentence-transformers / OpenAI embeddings later without changing
KnowledgeStore.search_vector -- the interface is what matters.
"""
from __future__ import annotations

import hashlib
import math
import re

_WORD = re.compile(r"[A-Za-z0-9_]{2,}")


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError("dimension mismatch")
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


class HashingVectorizer:
    """Char n-gram hashing embedder: deterministic, dependency-free."""

    def __init__(self, dim: int = 256, ngram: int = 3) -> None:
        self.dim = dim
        self.ngram = ngram

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = _WORD.findall((text or "").lower())
        for token in tokens:
            for n in range(2, min(self.ngram + 1, len(token) + 1)):
                for i in range(len(token) - n + 1):
                    gram = token[i:i + n]
                    digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
                    bucket = int.from_bytes(digest[:4], "big") % self.dim
                    sign = 1.0 if digest[4] & 1 else -1.0
                    vec[bucket] += sign
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    def similarity(self, a: str, b: str) -> float:
        return cosine(self.embed(a), self.embed(b))
