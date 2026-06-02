"""Long-running shadow scanner_news_event — runs the REAL evaluate_event +
bracket math on every new test-feed entry, with order submit DISABLED.
Mirrors live scanner_news_event timing (30s poll, market-hours only).

Output: logs/shadow_news_event.jsonl (one record per would-fire decision +
periodic cycle summaries).

Run under the LIVE trading venv (has tradier/yaml/indicators):
    .venv\\Scripts\\python.exe newsfeed\\shadow_news_event.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))

from _boot import configure_io
configure_io()
import truststore
truststore.inject_into_ssl()
from dotenv import load_dotenv
load_dotenv(ROOT / "secrets" / ".env")

import yaml
import scanner_news_event as S
from news import headline_matches_ticker  # noqa: F401  (kept for parity / future use)
from strategy_womack import WomackParams, compute_bracket, size_position
from tradier import Tradier, TradierConfig

TEST_FEED = ROOT / "logs" / "newsfeed_test.jsonl"
OUT_LOG = ROOT / "logs" / "shadow_news_event.jsonl"
SEEN_PATH = ROOT / "logs" / ".shadow_news_event_seen.json"
POLL_SECONDS = 30


def load_seen() -> set[int]:
    if SEEN_PATH.exists():
        try:
            return set(json.loads(SEEN_PATH.read_text()))
        except Exception:
            pass
    return set()


def save_seen(ids: set[int]) -> None:
    if len(ids) > 10000:
        ids = set(sorted(ids)[-10000:])
    SEEN_PATH.write_text(json.dumps(sorted(ids)))


def tail_new(seen: set[int]) -> list[dict]:
    if not TEST_FEED.exists():
        return []
    out: list[dict] = []
    for line in TEST_FEED.read_text(encoding="utf-8").splitlines():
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


def log(record: dict) -> None:
    OUT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with OUT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def main() -> int:
    cfg = TradierConfig.from_env()
    if not cfg.is_sandbox:
        print("[REFUSE] not sandbox — shadow refuses to run.")
        return 2
    client = Tradier(cfg)

    params = WomackParams.from_yaml(
        yaml.safe_load((ROOT / "config" / "strategy_womack.yaml").read_text()))
    universe = S.load_universe()
    seen = load_seen()
    boot_ts = time.time()
    cycle = 0

    print(f"[BOOT] shadow scanner_news_event. universe={len(universe)} "
          f"seen={len(seen)} feed={TEST_FEED} out={OUT_LOG}")
    print("[BOOT] SUBMIT DISABLED. Live daemons + governor untouched.")

    while True:
        if not S.in_market_hours():
            time.sleep(60)
            continue
        cycle += 1
        held = S.get_held(client)
        try:
            equity = float(client.balances()["balances"].get("total_equity", 0))
        except Exception:
            equity = 0.0

        new_events = tail_new(seen)
        if not new_events:
            time.sleep(POLL_SECONDS)
            continue

        evaluated = 0
        would_fire = 0
        for ev in new_events:
            seen.add(ev.get("id", 0))
            if ev.get("ts", 0) < boot_ts - S.MAX_EVENT_AGE_SECONDS:
                continue
            evaluated += 1
            signal = S.evaluate_event(ev, client, params, universe, held)
            if signal is None:
                continue
            qty = size_position(equity, signal["price"], signal["atr_14"], params)
            entry, stop, take = compute_bracket(signal["price"], signal["atr_14"], params)
            would_fire += 1
            rec = {
                "ts": time.time(),
                "ticker": signal["ticker"],
                "category": signal["category"],
                "score": signal["score"],
                "headline": signal["headline"][:200],
                "would_fire": True,
                "qty": qty,
                "entry": round(entry, 4),
                "stop": round(stop, 4),
                "take": round(take, 4),
                "submitted": False,
            }
            log(rec)
            print(f"[WOULD-FIRE] {signal['ticker']} {signal['category']}/s{signal['score']} "
                  f"qty {qty} @ {entry:.2f} stop {stop:.2f} take {take:.2f}")

        save_seen(seen)
        if evaluated:
            log({"ts": time.time(), "cycle": cycle, "evaluated": evaluated,
                 "would_fire": would_fire, "new_events": len(new_events)})
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
