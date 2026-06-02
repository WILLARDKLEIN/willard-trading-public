"""Dedup helper for log_learning actions.

The agentic loop (supervisor every 15min, strategist 2x/day) tends to
re-derive the same insight and log it again under a slightly different
topic. Left unchecked this floods research/learnings/ with near-duplicates
(observed: 5x csco_pead, 4x hal_blacklist).

is_duplicate_learning() compares a candidate topic+body against learnings
already on disk within a recent window. Heuristic — Jaccard word-set
overlap. Tunable thresholds; conservative by default so genuinely new
learnings still get through.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEARNINGS = ROOT / "research" / "learnings"

_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "in", "of", "to", "and",
    "on", "for", "not", "no", "with", "as", "at", "by", "it", "its", "this",
    "that", "from", "but", "or", "be", "has", "had", "have", "still",
    "2026", "2025",
}


def _wordset(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_duplicate_learning(topic: str, body: str = "",
                           window_days: int = 14,
                           topic_threshold: float = 0.6,
                           body_threshold: float = 0.75) -> str | None:
    """Return the filename of a matching recent learning, or None.

    A candidate is a duplicate if its topic OR its body overlaps strongly
    with an existing learning from the last `window_days` days.
    """
    if not LEARNINGS.exists():
        return None

    new_topic = _wordset(topic)
    new_body = _wordset(body)
    if not new_topic:
        return None

    cutoff = date.today() - timedelta(days=window_days)

    for f in LEARNINGS.glob("*.md"):
        m = re.match(r"(\d{4}-\d{2}-\d{2})_(.+)", f.stem)
        if not m:
            continue
        try:
            fdate = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if fdate < cutoff:
            continue

        if _jaccard(new_topic, _wordset(m.group(2))) >= topic_threshold:
            return f.name

        if new_body:
            try:
                existing_body = _wordset(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if _jaccard(new_body, existing_body) >= body_threshold:
                return f.name

    return None
