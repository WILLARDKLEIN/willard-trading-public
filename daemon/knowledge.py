"""Lightweight retrieval over the learnings knowledge base (Phase 1 RAG).

The agentic loop accumulates markdown notes in research/learnings/. Until
now supervisor/strategist only saw INDEX.md (titles). This module ranks
the full learnings by relevance to the current market context using BM25
— pure stdlib, no embedding model, no torch — so the agents reason
against the notes that actually matter this cycle.

The corpus is small (~50 docs) so it is re-indexed on every call: always
fresh, no stale cache when new learnings land.

When the corpus grows large, or a local embedding model is available on
the Spark, swap the ranking inside retrieve() — the public interface
(retrieve / retrieve_context_block) stays the same.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEARNINGS = ROOT / "research" / "learnings"

_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "in", "of", "to", "and",
    "on", "for", "not", "no", "with", "as", "at", "by", "it", "its", "this",
    "that", "from", "but", "or", "be", "has", "had", "have", "will", "we",
    "our", "you", "if", "so", "than", "then", "when", "what", "which",
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_K1 = 1.5
_B = 0.75


def _tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall((text or "").lower())
            if len(t) > 2 and t not in _STOPWORDS]


def _load_corpus(corpus_dir: Path) -> list[tuple[str, str]]:
    docs: list[tuple[str, str]] = []
    if not corpus_dir.exists():
        return docs
    for f in sorted(corpus_dir.glob("*.md")):
        try:
            docs.append((f.name, f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return docs


def retrieve(query: str, corpus_dir: Path = LEARNINGS,
             k: int = 5, min_score: float = 0.5) -> list[tuple[str, str, float]]:
    """BM25-rank corpus docs against query. Returns top-k (name, text, score)."""
    docs = _load_corpus(corpus_dir)
    q_terms = _tokenize(query)
    if not docs or not q_terms:
        return []

    tokenized = [(name, _tokenize(text), text) for name, text in docs]
    n = len(tokenized)
    dls = [len(toks) for _, toks, _ in tokenized]
    avgdl = (sum(dls) / n) if n else 1.0

    df: dict[str, int] = {}
    for _, toks, _ in tokenized:
        for t in set(toks):
            df[t] = df.get(t, 0) + 1

    scored: list[tuple[str, str, float]] = []
    for (name, toks, text), dl in zip(tokenized, dls):
        tf: dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        score = 0.0
        for qt in set(q_terms):
            f = tf.get(qt, 0)
            if not f:
                continue
            idf = math.log(1 + (n - df[qt] + 0.5) / (df[qt] + 0.5))
            denom = f + _K1 * (1 - _B + _B * dl / avgdl)
            score += idf * (f * (_K1 + 1)) / denom
        if score >= min_score:
            scored.append((name, text, score))

    scored.sort(key=lambda x: -x[2])
    return scored[:k]


def retrieve_context_block(query: str, k: int = 5,
                            max_chars: int = 6000) -> str:
    """Formatted markdown block for injection into an LLM context window.

    Empty string if nothing relevant — caller appends only when non-empty.
    """
    hits = retrieve(query, k=k)
    if not hits:
        return ""
    parts = ["## Relevant past learnings (retrieved for this cycle)\n"
             "_Ranked by relevance to current tickers/news. Reason against "
             "these — confirm, refine, or contradict them._\n"]
    for name, text, score in hits:
        parts.append(f"### {name}  (relevance {score:.1f})\n{text.strip()}\n")
    block = "\n".join(parts)
    if len(block) > max_chars:
        block = block[:max_chars - 20] + "\n…(trimmed)"
    return block
