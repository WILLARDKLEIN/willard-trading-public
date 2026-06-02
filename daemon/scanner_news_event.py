"""News-event-driven autonomous entry scanner.

Tails logs/news_feed.jsonl (written by news_scanner.py). On entries that
classify as upgrade or analyst_pt_change for tickers we don't already hold,
runs same gates as Womack scanner and fires OTOCO bracket via executor +
governor.

Different from scanner_womack.py:
- Realtime (within ~10min of news arrival) vs monthly recommendation cycle
- Event-discrete vs aggregate
- Catches the first-48h drift that Womack monthly misses
- Reuses news_scanner's Finnhub calls — zero extra API budget

Cold-start: skips events already on disk; only fires on entries newer than
boot time minus MAX_EVENT_AGE_SECONDS.

Run: .venv\\Scripts\\python.exe daemon\\scanner_news_event.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

import decision_log  # noqa: E402
from executor import auto_submit, stage_tradier_order  # noqa: E402
from governor import Governor  # noqa: E402
from indicators import atr, last_close, sma  # noqa: E402
from news import headline_matches_ticker  # noqa: E402
from strategy_womack import WomackParams, compute_bracket, size_position  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
FEED_PATH = LOGS / "news_feed.jsonl"
SEEN_PATH = LOGS / ".news_event_seen.json"

ET = ZoneInfo("America/New_York")
POLL_SECONDS = 30  # tail every 30s
MAX_EVENT_AGE_SECONDS = 7200  # ignore events older than 2 hrs
ELIGIBLE_CATEGORIES = {"upgrade", "analyst_pt_change"}
MIN_SCORE = 5
# Score=5 events must contain a broker-action term to suppress listicle false-positives.
# Score>=6 bypasses this gate (earnings_beat=8, acquisition=9, etc. are already specific).
BROKER_TERMS = {
    "raises", "upgrades", "upgrade", "downgrades", "downgrade",
    "initiates", "reiterates", "maintains", "reinstates",
    "price target", "price-target", "price forecast", "pt$", "pt ",
    "outperform", "overweight", "underweight", "buy rating", "sell rating",
    "cuts ", "lowers ", "drops ", "boosts ",
}
BROKER_SPECIFICITY_MAX_SCORE = 5  # apply gate only when score <= this

def has_broker_signal(headline: str) -> bool:
    """Return True if headline contains a broker-action term (case-insensitive)."""
    h = headline.lower()
    return any(term in h for term in BROKER_TERMS)


def in_market_hours() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    from datetime import time as dtime
    return dtime(9, 30) <= now_et.time() <= dtime(16, 0)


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


def load_universe() -> set[str]:
    path = CONFIG / "universe_sp500.txt"
    if not path.exists():
        return set()
    return {line.strip().upper()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def tail_feed_new(seen: set[int]) -> list[dict]:
    if not FEED_PATH.exists():
        return []
    out: list[dict] = []
    with FEED_PATH.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("id") in seen:
                continue
            out.append(r)
    return out


def get_held(tradier_client: Tradier) -> set[str]:
    try:
        data = tradier_client.positions()
    except Exception:
        return set()
    pos = data.get("positions")
    if not pos or pos == "null":
        return set()
    items = pos.get("position", [])
    if isinstance(items, dict):
        items = [items]
    return {p.get("symbol", "").upper() for p in items if p.get("symbol")}


def evaluate_event(event: dict, tradier_client: Tradier, params: WomackParams,
                    universe: set[str], held: set[str]) -> dict | None:
    """Return signal dict if event should fire, else None."""
    ticker = event.get("ticker", "").upper()
    if ticker not in universe:
        return None
    if ticker in held:
        return None
    if event.get("category") not in ELIGIBLE_CATEGORIES:
        return None
    score = event.get("score", 0)
    if score < MIN_SCORE:
        return None
    headline = event.get("headline", "")
    if score <= BROKER_SPECIFICITY_MAX_SCORE and not has_broker_signal(headline):
        return None
    if not headline_matches_ticker(headline, ticker):
        print(f"[TICKER-MISMATCH BLOCKED] {ticker} | {headline[:100]}")
        return None
    age = time.time() - event.get("datetime", 0)
    if age > MAX_EVENT_AGE_SECONDS:
        return None

    price = last_close(tradier_client, ticker)
    if price is None or price < params.min_price or price > params.max_price:
        return None
    sma_20 = sma(tradier_client, ticker, period=20)
    if sma_20 is None or (params.require_above_20d_sma and price < sma_20):
        return None
    atr_14 = atr(tradier_client, ticker, period=14)
    if atr_14 is None or atr_14 <= 0:
        return None

    return {
        "ticker": ticker, "price": price, "sma_20": sma_20, "atr_14": atr_14,
        "headline": headline,
        "category": event.get("category", ""),
        "score": score,
    }


def fire(signal: dict, tradier_client: Tradier, governor: Governor,
          params: WomackParams) -> dict:
    bal = tradier_client.balances()["balances"]
    equity = float(bal.get("total_equity", 0))
    if equity <= 0:
        return {"ok": False, "message": "zero equity"}

    qty = size_position(equity, signal["price"], signal["atr_14"], params)
    entry, stop, take = compute_bracket(signal["price"], signal["atr_14"], params)

    thesis = (f"News-event: {signal['category']} score {signal['score']} | "
                f"{signal['headline'][:100]}")

    record = stage_tradier_order(
        LOGS,
        ticker=signal["ticker"],
        kind="dip_buy",
        price=signal["price"],
        trigger=signal["price"],
        thesis=thesis,
        stop_pct=params.stop_atr_mult * signal["atr_14"] / max(signal["price"], 0.01),
        take_pct=params.take_atr_mult * signal["atr_14"] / max(signal["price"], 0.01),
    )
    # ATR-based override
    record["qty"] = qty
    record["limit_price"] = entry
    record["stop_price"] = stop
    record["take_price"] = take
    record["summary"] = (f"BUY {qty} {signal['ticker']} @ limit {entry:.2f} "
                          f"(stop {stop:.2f} / take {take:.2f}) [NEWS-EVENT]")

    p = LOGS / "tradier_pending.jsonl"
    records = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").strip().split("\n"):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except Exception:
                    pass
    for r in records:
        if r["order_id"] == record["order_id"]:
            r.update(record)
    with p.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")

    return auto_submit(LOGS, record["order_id"], tradier_client, governor)


def main() -> int:
    try:
        cfg = TradierConfig.from_env()
        client = Tradier(cfg)
    except RuntimeError as e:
        print(f"[BOOT FATAL] Tradier: {e}")
        return 1
    if not cfg.is_sandbox:
        print("[BOOT REFUSE] news-event scanner only in sandbox.")
        return 2

    governor_cfg = yaml.safe_load((CONFIG / "governor.yaml").read_text())
    governor = Governor(governor_cfg, LOGS / "governor_state.json")

    params_raw = yaml.safe_load((CONFIG / "strategy_womack.yaml").read_text())
    params = WomackParams.from_yaml(params_raw)
    universe = load_universe()
    seen = load_seen()
    cold = len(seen) == 0
    boot_ts = time.time()

    print(f"[BOOT] news-event scanner. universe={len(universe)} "
           f"seen={len(seen)} cold={cold}")
    if cold:
        # Cold-start seed: only suppress events older than 1 hour. Recent
        # events stay evaluable so a launch-day upgrade still fires.
        # (Bug fix 2026-05-15: previously seeded ALL feed entries → COHR
        # upgrade got skipped on boot.)
        cold_cutoff = time.time() - 3600
        seeded = 0
        kept = 0
        for r in tail_feed_new(seen):
            if r.get("ts", 0) < cold_cutoff:
                seen.add(r.get("id", 0))
                seeded += 1
            else:
                kept += 1
        save_seen(seen)
        print(f"[BOOT] cold-start: seeded {seeded} old events, "
              f"{kept} recent events stay evaluable")

    # Heartbeat counters — without these the log is silent for days when
    # nothing fires, and a hung scanner is indistinguishable from a quiet one.
    HB_INTERVAL = 600  # seconds
    last_beat = time.time()
    hb_cycles = hb_evaluated = hb_skipped_old = hb_fires = 0

    while True:
        if not in_market_hours():
            time.sleep(60)
            continue

        hb_cycles += 1
        held = get_held(client)
        new_events = tail_feed_new(seen)
        fired = 0
        evaluated = 0
        for ev in new_events:
            seen.add(ev.get("id", 0))
            if ev.get("ts", 0) < boot_ts - MAX_EVENT_AGE_SECONDS:
                hb_skipped_old += 1
                continue
            evaluated += 1
            signal = evaluate_event(ev, client, params, universe, held)
            if signal is None:
                continue
            decision_log.record("news_event", "signal",
                                ticker=signal["ticker"], side="buy",
                                category=signal.get("category"),
                                score=signal.get("score"))
            print(f"[NEWS-EVENT FIRE] {signal['ticker']} "
                   f"{signal['category']}/s{signal['score']} "
                   f"price={signal['price']:.2f}")
            result = fire(signal, client, governor, params)
            print(f"[NEWS-EVENT RESULT] {result.get('message', '?')}")
            fired += 1

        hb_evaluated += evaluated
        hb_fires += fired
        if evaluated:
            decision_log.record("news_event", "scan", evaluated=evaluated,
                                fires=fired, new_events=len(new_events))
        if time.time() - last_beat >= HB_INTERVAL:
            print(f"[NEWS-EVENT HB] cycles={hb_cycles} "
                  f"evaluated={hb_evaluated} skipped_old={hb_skipped_old} "
                  f"fires={hb_fires} seen={len(seen)}")
            last_beat = time.time()
            hb_cycles = hb_evaluated = hb_skipped_old = hb_fires = 0
        save_seen(seen)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
