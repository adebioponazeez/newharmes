"""Knowledge-centric self-improvement layer (L7: persistent, shared knowledge).

Grounded on: arXiv:2607.19592 "Knowledge-Centric Self-Improvement"
(July 2026, github.com/recursive-knowledge/KSI) -- the persistent object is a
curated, shared knowledge base; agents stay disposable.  Also grounded on the
original artifact's "three-layer accumulation" (model/harness/context): we
persist the *context* layer (task evidence + distilled lessons) explicitly and
leave model/harness untouched -- a change to the knowledge base can never break
an agent.

Design invariants (all tested):
  * dedup by (source, normalized text) -- no duplicated evidence,
  * search is deterministic (keyword overlap + recency, no ML),
  * prune keeps the highest-value entries, capped size,
  * export/import round-trips for cross-workspace sync (Terminus),
  * JSONL persistence, stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class KnowledgeEntry:
    entry_id: str
    dedup_key: str
    source: str
    domain: str
    text: str
    tags: tuple[str, ...]
    origin: str  # local | factory | research | sync
    created_at: float
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "dedup_key": self.dedup_key,
            "source": self.source,
            "domain": self.domain,
            "text": self.text,
            "tags": list(self.tags),
            "origin": self.origin,
            "created_at": self.created_at,
            "score": self.score,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KnowledgeEntry":
        return cls(
            entry_id=data["entry_id"],
            dedup_key=data["dedup_key"],
            source=data["source"],
            domain=data["domain"],
            text=data["text"],
            tags=tuple(data.get("tags", ())),
            origin=data.get("origin", "local"),
            created_at=data.get("created_at", 0.0),
            score=data.get("score", 1.0),
        )


class KnowledgeStore:
    """Persistent, deduplicated, ranked knowledge base (context layer only)."""

    def __init__(self, path: Path | str | None = None,
                 now_fn: Any = time.time,
                 vectorizer: Any = None) -> None:
        self.path = Path(path) if path else None
        self.now_fn = now_fn
        self.vectorizer = vectorizer
        self._entries: dict[str, KnowledgeEntry] = {}  # entry_id -> entry
        if self.path and self.path.exists():
            self.load(self.path)

    # -- writes -------------------------------------------------------------
    def record(self, source: str, text: str, domain: str = "general",
               tags: tuple[str, ...] = (), origin: str = "local",
               score: float = 1.0) -> KnowledgeEntry:
        norm = " ".join(text.lower().split())
        dedup_key = hashlib.sha256(f"{source}|{norm}".encode("utf-8")).hexdigest()[:12]
        for existing in self._entries.values():
            if existing.dedup_key == dedup_key:
                updated = KnowledgeEntry(
                    entry_id=existing.entry_id,
                    dedup_key=dedup_key,
                    source=source,
                    domain=domain or existing.domain,
                    text=text,
                    tags=tuple(sorted(set(existing.tags) | set(tags))) if tags else existing.tags,
                    origin=existing.origin,
                    created_at=existing.created_at,
                    score=max(existing.score, score),
                )
                self._entries[updated.entry_id] = updated
                self.save()
                return updated
        entry = KnowledgeEntry(
            entry_id=hashlib.sha256(dedup_key.encode()).hexdigest()[:12],
            dedup_key=dedup_key,
            source=source,
            domain=domain,
            text=text,
            tags=tuple(sorted(set(tags))),
            origin=origin,
            created_at=self.now_fn(),
            score=score,
        )
        self._entries[entry.entry_id] = entry
        self.save()
        return entry

    # -- reads --------------------------------------------------------------
    def search(self, query: str, top_k: int = 5, domain: str | None = None) -> list[KnowledgeEntry]:
        terms = [t for t in query.lower().split() if len(t) > 2]
        now = self.now_fn()
        scored: list[tuple[float, KnowledgeEntry]] = []
        for entry in self._entries.values():
            if domain and entry.domain != domain:
                continue
            haystack = f"{entry.text} {' '.join(entry.tags)} {entry.source}".lower()
            overlap = sum(1 for t in terms if t in haystack)
            if overlap == 0 and terms:
                continue
            recency = 1.0 / (1.0 + max(now - entry.created_at, 0.0) / 86400.0)
            scored.append((overlap + 0.5 * recency + 0.001 * entry.score, entry))
        scored.sort(key=lambda pair: (-pair[0], -pair[1].created_at))
        return [entry for _, entry in scored[:top_k]]

    def search_vector(self, query: str, top_k: int = 5,
                      domain: str | None = None, min_similarity: float = 0.05
                      ) -> list[KnowledgeEntry]:
        """Vector-similarity search (deterministic hashing embedder by default).

        Falls back to keyword search when no vectorizer is configured so the
        store is always usable.
        """
        if self.vectorizer is None:
            return self.search(query, top_k=top_k, domain=domain)
        qv = self.vectorizer.embed(query)
        scored: list[tuple[float, KnowledgeEntry]] = []
        for entry in self._entries.values():
            if domain and entry.domain != domain:
                continue
            from engine.vectors import cosine
            sim = cosine(qv, self.vectorizer.embed(f"{entry.text} {' '.join(entry.tags)}"))
            if sim >= min_similarity:
                scored.append((sim, entry))
        scored.sort(key=lambda pair: (-pair[0], -pair[1].created_at))
        return [entry for _, entry in scored[:top_k]]

    def stats(self) -> dict[str, Any]:
        by_origin: dict[str, int] = {}
        by_domain: dict[str, int] = {}
        for entry in self._entries.values():
            by_origin[entry.origin] = by_origin.get(entry.origin, 0) + 1
            by_domain[entry.domain] = by_domain.get(entry.domain, 0) + 1
        return {"entries": len(self._entries), "by_origin": by_origin, "by_domain": by_domain}

    def prune(self, max_entries: int = 1000) -> int:
        if len(self._entries) <= max_entries:
            return 0
        ordered = sorted(self._entries.values(), key=lambda e: (-e.score, -e.created_at))
        keep = {e.entry_id: e for e in ordered[:max_entries]}
        removed = len(self._entries) - len(keep)
        self._entries = keep
        self.save()
        return removed

    # -- persistence / sync -------------------------------------------------
    def export(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in sorted(self._entries.values(), key=lambda e: e.entry_id)]

    def import_(self, entries: list[dict[str, Any]]) -> int:
        added = 0
        for data in entries:
            entry = KnowledgeEntry.from_dict(data)
            if entry.entry_id not in self._entries:
                self._entries[entry.entry_id] = entry
                added += 1
        self.save()
        return added

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as fh:
            for entry in self._entries.values():
                fh.write(json.dumps(entry.to_dict(), sort_keys=True) + "\n")

    def load(self, path: Path | str) -> None:
        p = Path(path)
        if not p.exists():
            return
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = KnowledgeEntry.from_dict(json.loads(line))
            self._entries[entry.entry_id] = entry
