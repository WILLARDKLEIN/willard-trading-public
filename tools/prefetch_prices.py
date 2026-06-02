"""Parallel price-cache prefetch for the PEAD corpus.

Fetches history + info for every corpus ticker concurrently and
writes data/price_cache/. Separating the slow network phase from the
feature compute lets enrich_backfill.py then run offline in minutes.

Concurrency pipelines throughput up to Yahoo's per-IP rate limit; a
rate-limited fetch returns empty and is retried with backoff. Empty
results are never cached, so a re-run mops up whatever failed —
resume is by cache-file presence.

Run on the Spark:
    .venv/bin/python tools/prefetch_prices.py [workers]
"""
import concurrent.futures as cf
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from enrich_backfill import CACHE, SRC, _cache_path, fetch_raw  # noqa: E402

RETRIES = 3


def universe() -> list[str]:
    tickers = set()
    for line in SRC.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            tk = json.loads(line).get("ticker")
        except Exception:
            continue
        if tk:
            tickers.add(tk)
    # regime tickers must be cached too
    return sorted(tickers) + ["SPY", "^VIX"]


def fetch_one(ticker: str) -> tuple[str, int]:
    """Fetch + cache one ticker. Returns (ticker, n_bars). 0 on fail."""
    want_info = ticker not in ("SPY", "^VIX")
    for attempt in range(RETRIES):
        raw = fetch_raw(ticker, want_info)
        if raw.get("bars"):
            CACHE.mkdir(parents=True, exist_ok=True)
            _cache_path(ticker).write_text(json.dumps(raw),
                                           encoding="utf-8")
            return ticker, len(raw["bars"])
        time.sleep(3 * (attempt + 1))   # backoff on empty (rate-limited)
    return ticker, 0


def main() -> int:
    workers = next((int(a) for a in sys.argv[1:] if a.isdigit()), 8)
    tickers = universe()
    todo = [t for t in tickers if not _cache_path(t).exists()]
    print(f"[PREFETCH] {len(todo)} to fetch "
          f"({len(tickers) - len(todo)} already cached), "
          f"{workers} workers", flush=True)

    done = ok = 0
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for ticker, n in ex.map(fetch_one, todo):
            done += 1
            if n:
                ok += 1
            if done % 100 == 0:
                rate = done / (time.time() - t0)
                eta = (len(todo) - done) / rate / 60 if rate else 0
                print(f"  {done}/{len(todo)}  ok={ok}  "
                      f"{rate:.1f}/s  eta {eta:.0f}m", flush=True)
    miss = len(todo) - ok
    print(f"[PREFETCH DONE] cached {ok}/{len(todo)}  "
          f"({miss} still missing - re-run to retry)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
