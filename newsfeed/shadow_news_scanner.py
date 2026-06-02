"""Long-running shadow news scanner — newsfeed aggregator on a 10-min cycle
over the SAME universe the live news_scanner.py watches. Writes the SAFE
logs/newsfeed_test.jsonl, never the live news_feed.jsonl.

Provides the input stream for shadow_news_event (fire-OFF gate check).

Run under the newsfeed venv (has httpx):
    newsfeed\\.venv\\Scripts\\python.exe newsfeed\\shadow_news_scanner.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))              # newsfeed package importable
sys.path.insert(0, str(ROOT / "daemon"))   # daemon _boot importable

from _boot import configure_io
configure_io()
import truststore
truststore.inject_into_ssl()
from dotenv import load_dotenv
load_dotenv(ROOT / "secrets" / ".env")

import yaml

from newsfeed.aggregator import gather_universe
from newsfeed.cache import TTLCache
from newsfeed.feed_adapter import write_records, TEST_FEED, LIVE_FEED

ET = ZoneInfo("America/New_York")
POLL_MINUTES = 10
CONFIG = ROOT / "config"
# Durable per-cycle metrics. A .jsonl in logs/ root (NOT logs/daemon_logs/, and
# NOT a .log) so launch_all's morning *.log rotation + archive-prune can't erase
# the cache/throughput trend across restarts — the Stage-B cache-fix is only
# verifiable with history that survives a daemon bounce.
METRICS = ROOT / "logs" / "newsfeed_metrics.jsonl"


def write_metric(record: dict) -> None:
    try:
        with METRICS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except Exception as e:
        print(f"[METRIC ERR] {type(e).__name__}: {e}", file=sys.stderr)


def in_scan_window() -> bool:
    """Match live news_scanner: weekday 07:00-17:00 ET (incl premarket)."""
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    return dtime(7, 0) <= now_et.time() <= dtime(17, 0)


def gather_universe_tickers() -> list[str]:
    """Replicate live news_scanner.gather_universe — watchlists + holdings."""
    universe: set[str] = set()
    for fname in ("watchlist_webull.yaml", "watchlist_tradier.yaml"):
        path = CONFIG / fname
        if not path.exists():
            continue
        wl = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for kind in ("dip_buy", "bounce", "profit_take"):
            for entry in wl.get(kind, []) or []:
                if isinstance(entry, dict) and entry.get("ticker"):
                    universe.add(entry["ticker"])
        for k in ("holdings_margin", "holdings_ira"):
            for sym in wl.get(k, []) or []:
                universe.add(sym)
    return sorted(universe)


def main() -> int:
    if TEST_FEED.resolve() == LIVE_FEED.resolve():
        print("[REFUSE] TEST_FEED == LIVE_FEED — aborting.")
        return 2

    tickers = gather_universe_tickers()
    print(f"[BOOT] shadow news scanner watching {len(tickers)} tickers: {tickers}")
    print(f"[BOOT] writing -> {TEST_FEED}")
    cache = TTLCache()
    cycle = 0

    while True:
        if not in_scan_window():
            print(f"[{datetime.now(ET).strftime('%H:%M')}] outside scan window, sleeping 5 min")
            time.sleep(300)
            continue
        cycle += 1
        t0 = time.time()
        try:
            results = asyncio.run(gather_universe(tickers, cache=cache))
            written = write_records(results, min_score=4)
        except Exception as e:
            print(f"[CYCLE ERR] {type(e).__name__}: {e}", file=sys.stderr)
            time.sleep(60)
            continue
        total = sum(len(v) for v in results.values())
        material = sum(1 for v in results.values() for e in v if e.material)
        dt = time.time() - t0
        stats = cache.stats()
        print(f"[{datetime.now(ET).strftime('%H:%M')}] cycle {cycle}: "
              f"{total} items, {material} material, {written} new -> test feed "
              f"({dt:.1f}s, cache {stats})")
        write_metric({
            "ts": time.time(),
            "cycle": cycle,
            "tickers": len(tickers),
            "items": total,
            "material": material,
            "written": written,
            "duration_s": round(dt, 2),
            "cache_hits": stats.get("hits"),
            "cache_misses": stats.get("misses"),
            "cache_entries": stats.get("entries"),
            "cache_hit_rate": stats.get("hit_rate"),
        })
        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
