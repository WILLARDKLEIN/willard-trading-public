"""Output adapter: write material items to a news_feed-schema JSONL.

DEFAULT TARGET IS A SEPARATE TEST FILE (logs/newsfeed_test.jsonl), NOT the
live logs/news_feed.jsonl. The live file is tailed by scanner_news_event.py,
which FIRES SANDBOX TRADES off it. Writing there from an unproven fork could
trigger real (sandbox) orders. write_records() refuses the live path unless
force=True is passed explicitly.
"""
from __future__ import annotations

import json
from pathlib import Path

from .aggregator import Enriched

_ROOT = Path(__file__).resolve().parent.parent
LOGS = _ROOT / "logs"
TEST_FEED = LOGS / "newsfeed_test.jsonl"
LIVE_FEED = LOGS / "news_feed.jsonl"          # guarded — do not write here
_TEST_SEEN = LOGS / ".newsfeed_test_seen.json"


def _load_seen(path: Path) -> set[int]:
    if path.exists():
        try:
            return set(json.loads(path.read_text()))
        except Exception:
            pass
    return set()


def _save_seen(path: Path, ids: set[int]) -> None:
    if len(ids) > 5000:
        ids = set(sorted(ids)[-5000:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(ids)))


def write_records(results: dict[str, list[Enriched]],
                  out_path: Path = TEST_FEED,
                  seen_path: Path = _TEST_SEEN,
                  min_score: int = 4,
                  force: bool = False) -> int:
    """Append new material items (score >= min_score) to out_path. Dedup by id.

    Returns count written. Refuses the live feed unless force=True.
    """
    if out_path.resolve() == LIVE_FEED.resolve() and not force:
        raise RuntimeError(
            "Refusing to write the LIVE news_feed.jsonl (drives trade firing). "
            "Pass force=True only after the fork is validated.")
    # Defense-in-depth: clamp out_path under logs/ to block --out path traversal
    # from the CLI (e.g. --out ../../secrets/.env). force=True bypasses for the
    # eventual live cutover only.
    try:
        out_path.resolve().relative_to(LOGS.resolve())
    except ValueError:
        if not force:
            raise RuntimeError(
                f"Refusing to write outside logs/: {out_path}. "
                f"Pass force=True only for the live cutover.")

    seen = _load_seen(seen_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with out_path.open("a", encoding="utf-8") as f:
        for _ticker, items in results.items():
            for e in items:
                if not e.material or e.score < min_score:
                    continue
                if e.item.id in seen:
                    continue
                seen.add(e.item.id)
                f.write(json.dumps(e.feed_record()) + "\n")
                written += 1
    _save_seen(seen_path, seen)
    return written
