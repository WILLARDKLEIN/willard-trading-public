"""Shadow consumer — runs scanner_news_event's REAL gate logic against the
newsfeed test feed, with order submission DISABLED.

Run under the LIVE trading venv (has tradier/yaml/indicators deps):
    .venv\\Scripts\\python.exe newsfeed\\shadow_pipeline.py [--feed PATH]

SAFETY: never calls auto_submit / stage_tradier_order / governor writes.
Only read-only Tradier calls (balances, positions, history for ATR/SMA).
Live daemons, live news_feed.jsonl and governor_state.json are untouched.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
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
import scanner_news_event as S            # real gate logic
from news import headline_matches_ticker
from strategy_womack import WomackParams, compute_bracket, size_position
from tradier import Tradier, TradierConfig

TEST_FEED = ROOT / "logs" / "newsfeed_test.jsonl"


def read_feed(path: Path) -> list[dict]:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def reject_reason(ev: dict, universe: set[str], held: set[str]) -> str:
    """Cheap, no-API bucketing of why an event won't fire (mirrors
    evaluate_event ordering). 'price_gates' means it passed all cheap gates
    but failed price/SMA/ATR (which evaluate_event checks via API)."""
    t = ev.get("ticker", "").upper()
    if t not in universe:
        return "not_in_universe"
    if t in held:
        return "already_held"
    if ev.get("category") not in S.ELIGIBLE_CATEGORIES:
        return f"category:{ev.get('category')}"
    score = ev.get("score", 0)
    if score < S.MIN_SCORE:
        return "low_score"
    if score <= S.BROKER_SPECIFICITY_MAX_SCORE and not S.has_broker_signal(ev.get("headline", "")):
        return "no_broker_term"
    if not headline_matches_ticker(ev.get("headline", ""), t):
        return "ticker_mismatch"
    if time.time() - ev.get("datetime", 0) > S.MAX_EVENT_AGE_SECONDS:
        return "stale"
    return "price_gates"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--feed", default=str(TEST_FEED))
    ap.add_argument("--max-age-hours", type=float, default=None,
                    help="override staleness gate to prove the fire path on a "
                         "no-fresh-news day (still never submits)")
    args = ap.parse_args()
    if args.max_age_hours is not None:
        S.MAX_EVENT_AGE_SECONDS = int(args.max_age_hours * 3600)
        print(f"[shadow] staleness gate overridden to {args.max_age_hours}h\n")

    cfg = TradierConfig.from_env()
    if not cfg.is_sandbox:
        print("[REFUSE] not sandbox — shadow harness aborts.")
        return 2
    client = Tradier(cfg)

    params = WomackParams.from_yaml(
        yaml.safe_load((ROOT / "config" / "strategy_womack.yaml").read_text()))
    universe = S.load_universe()
    held = S.get_held(client)
    try:
        equity = float(client.balances()["balances"].get("total_equity", 0))
    except Exception:
        equity = 0.0

    events = read_feed(Path(args.feed))
    print(f"[shadow] feed={args.feed}")
    print(f"[shadow] {len(events)} events | universe={len(universe)} "
          f"held={len(held)} equity=${equity:,.0f} | SUBMIT DISABLED\n")

    reasons: dict[str, int] = {}
    would_fire = []
    for ev in events:
        signal = S.evaluate_event(ev, client, params, universe, held)
        if signal is None:
            r = reject_reason(ev, universe, held)
            reasons[r] = reasons.get(r, 0) + 1
            continue
        qty = size_position(equity, signal["price"], signal["atr_14"], params)
        entry, stop, take = compute_bracket(signal["price"], signal["atr_14"], params)
        would_fire.append((signal, qty, entry, stop, take))

    print("=== rejection breakdown ===")
    for r, n in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {n:>4}  {r}")

    print(f"\n=== WOULD FIRE ({len(would_fire)}) — NOT submitted ===")
    for sig, qty, entry, stop, take in would_fire:
        print(f"  {sig['ticker']:<6} {sig['category']}/s{sig['score']}  "
              f"qty {qty} @ {entry:.2f}  stop {stop:.2f}  take {take:.2f}")
        print(f"         {sig['headline'][:90]}")
    if not would_fire:
        print("  (none — expected when no eligible upgrade/PT-change events present)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
