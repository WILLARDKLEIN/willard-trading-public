"""News scanner daemon — polls Finnhub for material catalysts.

Runs as its own process. Reads both watchlists + holdings, scans each
ticker every NEWS_POLL_MINUTES (default 10), dedupes by article id,
classifies material headlines, fires Telegram alerts for high-score
catalysts, appends every material item to logs/news_feed.jsonl for the
supervisor to consume.

Run: .venv\\Scripts\\python.exe daemon\\news_scanner.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

import yaml
from dotenv import load_dotenv

from news import NewsClient, classify_material, headline_matches_ticker
from telegram_bot import TelegramBot

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
SECRETS = ROOT / "secrets" / ".env"
SEEN_PATH = LOGS / ".news_seen_ids.json"
FEED_PATH = LOGS / "news_feed.jsonl"

ET = ZoneInfo("America/New_York")
POLL_MINUTES = 10
MIN_ALERT_SCORE = 8        # only fire Telegram on strong catalysts
MAX_ALERT_AGE_SECONDS = 1800  # only alert if article published in last 30 min
MAX_ALERTS_PER_CYCLE = 5   # global cap so a backlog can't flood


def load_yaml(name: str) -> dict:
    with (CONFIG / name).open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def gather_universe() -> list[str]:
    """Full universe scanned for news_feed.jsonl (supervisor consumes).
    Includes both Webull + Tradier watchlists + held positions."""
    universe: set[str] = set()
    for fname in ("watchlist_webull.yaml", "watchlist_tradier.yaml"):
        try:
            wl = load_yaml(fname)
        except FileNotFoundError:
            continue
        for kind in ("dip_buy", "bounce", "profit_take"):
            for entry in wl.get(kind, []):
                universe.add(entry["ticker"])
        for k in ("holdings_margin", "holdings_ira"):
            for sym in wl.get(k, []):
                universe.add(sym)
    return sorted(universe)


def gather_webull_universe() -> set[str]:
    """Webull-only — used to gate which news alerts hit Telegram.
    Per user policy: Telegram is for Willard's real-money plays only.
    Autonomous Tradier news still logs to news_feed.jsonl for supervisor.
    """
    universe: set[str] = set()
    try:
        wl = load_yaml("watchlist_webull.yaml")
    except FileNotFoundError:
        return universe
    for kind in ("dip_buy", "bounce", "profit_take"):
        for entry in wl.get(kind, []):
            universe.add(entry["ticker"])
    for k in ("holdings_margin", "holdings_ira"):
        for sym in wl.get(k, []):
            universe.add(sym)
    return universe


def load_seen() -> set[int]:
    if SEEN_PATH.exists():
        try:
            return set(json.loads(SEEN_PATH.read_text()))
        except Exception:
            pass
    return set()


def save_seen(ids: set[int]) -> None:
    if len(ids) > 5000:
        ids = set(list(ids)[-5000:])
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEEN_PATH.write_text(json.dumps(sorted(ids)))


def is_market_hours_or_premarket() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    return dtime(7, 0) <= now_et.time() <= dtime(17, 0)


_MD_CHARS = "_*[]()~`>#+-=|{}.!"


def _esc(s: str) -> str:
    """Strip Markdown-conflict chars; Telegram parse_mode=Markdown is fragile."""
    return s.replace("*", "").replace("_", "").replace("`", "").replace("[", "(").replace("]", ")")


def format_alert(item, category: str, score: int) -> tuple[str, str]:
    emoji = {
        "earnings_beat": "💰", "earnings_miss": "📉",
        "guidance_raise": "📈", "guidance_cut": "📉",
        "downgrade": "⬇️", "upgrade": "⬆️",
        "acquisition": "🤝", "lawsuit": "⚖️", "recall": "⚠️",
        "regulatory": "🏛️", "analyst_pt_change": "🎯",
        "insider": "👤",
    }.get(category, "📰")
    title = f"{emoji} NEWS — {item.ticker}  [{category} score {score}]"
    when = datetime.fromtimestamp(item.datetime).strftime("%H:%M ET")
    summary = _esc(item.summary[:300])
    headline = _esc(item.headline)
    body = (
        f"{headline}\n\n"
        f"Source: {item.source}  {when}\n\n"
        f"{summary}{'...' if len(item.summary) > 300 else ''}\n\n"
        f"{item.url}"
    )
    return title, body


def scan_once(client: NewsClient, tg: TelegramBot | None,
                universe: list[str], seen: set[int],
                allow_alerts: bool = True,
                webull_universe: set[str] | None = None) -> int:
    fired = 0
    feed_path = FEED_PATH
    feed_path.parent.mkdir(parents=True, exist_ok=True)
    now_unix = int(time.time())

    for ticker in universe:
        try:
            items = client.company_news(ticker, lookback_days=1)
        except Exception as e:
            print(f"[NEWS ERR] {ticker}: {e}", file=sys.stderr)
            continue

        for it in items:
            if it.id in seen:
                continue
            seen.add(it.id)
            material, cat, score = classify_material(it)
            if not material:
                continue
            if not headline_matches_ticker(it.headline, ticker):
                print(f"[FEED SKIP] ticker-mismatch {ticker} | {it.headline[:80]}",
                      file=sys.stderr)
                continue

            record = {
                "ts": time.time(),
                "ticker": ticker,  # use validated query ticker, not Finnhub's it.ticker (may diverge)
                "headline": it.headline,
                "summary": it.summary,
                "source": it.source,
                "url": it.url,
                "datetime": it.datetime,
                "id": it.id,
                "category": cat,
                "score": score,
            }
            with feed_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")

            if not allow_alerts:
                continue
            if score < MIN_ALERT_SCORE:
                continue
            if (now_unix - it.datetime) > MAX_ALERT_AGE_SECONDS:
                continue
            if fired >= MAX_ALERTS_PER_CYCLE:
                continue
            if not tg:
                continue
            if webull_universe is not None and ticker not in webull_universe:
                # Autonomous-only ticker. Already logged to feed for supervisor;
                # don't ping Willard's phone per Telegram=Webull-only policy.
                continue

            title, body = format_alert(it, cat or "unknown", score)
            tg.send_text(f"{title}\n\n{body}", markdown=False)
            fired += 1
            print(f"[NEWS ALERT] {title}")

        time.sleep(0.05)

    save_seen(seen)
    return fired


def main() -> int:
    load_dotenv(SECRETS)
    try:
        client = NewsClient()
    except RuntimeError as e:
        print(f"[BOOT FATAL] {e}")
        return 1

    try:
        tg = TelegramBot()
        print(f"[BOOT] Telegram wired for news alerts.")
    except RuntimeError as e:
        print(f"[BOOT] Telegram disabled: {e}")
        tg = None

    universe = gather_universe()
    webull_universe = gather_webull_universe()
    print(f"[BOOT] news scanner watching {len(universe)} tickers: {universe}")
    print(f"[BOOT] Telegram-alert filter (Webull only): {sorted(webull_universe)}")

    seen = load_seen()
    print(f"[BOOT] {len(seen)} previously-seen article ids loaded.")

    cold_start = len(seen) == 0
    if cold_start:
        print("[BOOT] cold start — first scan SILENT to seed dedup set "
               "and avoid backlog flood.")

    while True:
        if not is_market_hours_or_premarket():
            print(f"[{datetime.now(ET).strftime('%H:%M')}] outside scan window, sleeping 5 min")
            time.sleep(300)
            continue

        try:
            n = scan_once(client, tg, universe, seen,
                            allow_alerts=not cold_start,
                            webull_universe=webull_universe)
            print(f"[{datetime.now(ET).strftime('%H:%M')}] scan complete, "
                   f"{n} alerts fired, seen={len(seen)}, "
                   f"cold_start={cold_start}")
            cold_start = False
        except Exception as e:
            print(f"[SCAN ERR] {e}", file=sys.stderr)

        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
