"""Backfill EODHD earnings/estimates data for the PEAD corpus.

Pulls /api/fundamentals per ticker, caches the earnings-relevant
subtrees to data/eodhd_cache/, and extracts every historical EPS
surprise (real analyst estimate vs reported EPS) to
logs/eodhd_earnings.jsonl. This is the signal free price data cannot
provide.

Concurrent fetch; rate-limited / failed pulls retry with backoff.
Resume-safe: a re-run skips tickers already in the output.

Run on the Spark:
    .venv/bin/python tools/backfill_eodhd.py [workers]
"""
import concurrent.futures as cf
import json
import os
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / "secrets" / ".env")
KEY = os.environ.get("EODHD_API_KEY", "")

SRC = ROOT / "logs" / "decision_features_backfill.jsonl"
CACHE = ROOT / "data" / "eodhd_cache"
OUT = ROOT / "logs" / "eodhd_earnings.jsonl"

RETRIES = 3
# only the earnings-relevant subtrees are cached (full fundamentals
# JSON is ~1MB/ticker; these are ~50KB and hold everything PEAD needs)
KEEP = ("Earnings", "Highlights", "AnalystRatings", "SharesStats")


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
    return sorted(tickers)


def cache_path(ticker: str) -> Path:
    return CACHE / f"{ticker.replace('/', '-')}.json"


def fetch(ticker: str) -> dict | None:
    """Pull fundamentals for one ticker. None on persistent failure."""
    url = f"https://eodhd.com/api/fundamentals/{ticker}.US"
    for attempt in range(RETRIES):
        try:
            r = requests.get(url, params={"api_token": KEY, "fmt": "json"},
                             timeout=30)
            if r.status_code == 200:
                d = r.json()
                if isinstance(d, dict):
                    return {k: d[k] for k in KEEP if k in d}
            elif r.status_code in (404, 422):
                return {}          # ticker not on EODHD — don't retry
        except Exception:
            pass
        time.sleep(2 * (attempt + 1))
    return None


def get(ticker: str) -> dict | None:
    cp = cache_path(ticker)
    if cp.exists():
        try:
            return json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            pass
    d = fetch(ticker)
    if d is not None and d.get("Earnings"):
        CACHE.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(d), encoding="utf-8")
    return d


def extract(ticker: str, data: dict | None) -> list[dict]:
    """One record per historical earnings report."""
    recs = []
    hist = ((data or {}).get("Earnings") or {}).get("History") or {}
    for _, e in hist.items():
        if not isinstance(e, dict):
            continue
        rd = e.get("reportDate")
        if not rd:
            continue
        recs.append({
            "ticker": ticker,
            "report_date": rd,
            "fiscal_date": e.get("date"),
            "eps_actual": e.get("epsActual"),
            "eps_estimate": e.get("epsEstimate"),
            "surprise_pct": e.get("surprisePercent"),
            "before_after": e.get("beforeAfterMarket"),
        })
    return recs


def work(ticker: str) -> tuple[str, list[dict]]:
    return ticker, extract(ticker, get(ticker))


def main() -> int:
    if not KEY:
        print("[EODHD] FATAL: EODHD_API_KEY missing in secrets/.env")
        return 1
    workers = next((int(a) for a in sys.argv[1:] if a.isdigit()), 8)
    tickers = universe()

    done: set[str] = set()
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line).get("ticker"))
            except Exception:
                pass
    todo = [t for t in tickers if t not in done]
    print(f"[EODHD] {len(todo)} tickers to pull "
          f"({len(done)} already done), {workers} workers", flush=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    n = events = hit = 0
    t0 = time.time()
    with OUT.open("a", encoding="utf-8") as f, \
            cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for ticker, recs in ex.map(work, todo):
            n += 1
            if recs:
                hit += 1
                for r in recs:
                    f.write(json.dumps(r) + "\n")
                events += len(recs)
            if n % 100 == 0:
                rate = n / (time.time() - t0)
                eta = (len(todo) - n) / rate / 60 if rate else 0
                print(f"  {n}/{len(todo)}  tickers_with_data={hit}  "
                      f"events={events}  {rate:.1f}/s  eta {eta:.0f}m",
                      flush=True)
    print(f"[EODHD DONE] {events} earnings events from {hit} tickers "
          f"-> {OUT.name}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
