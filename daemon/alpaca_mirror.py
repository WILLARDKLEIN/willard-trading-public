"""Alpaca paper mirror daemon — parallel A/B track.

Shadows the Tradier autonomous track's BUY INTENT onto an Alpaca PAPER
account at $500 fractional scale. The intent stream is every buy the
executor attempted — decision_log signals.jsonl entries with
kind="fired" (governor allowed) or kind="blocked" (governor rejected).
For each, this daemon places the equity-scaled fractional-notional
equivalent on Alpaca and manages its exit — Alpaca fractional orders
have no OTOCO bracket, so stop / take is enforced here.

Reads INTENT (the pre-governor attempt set), not just governor-approved
fires. The Alpaca track therefore operates independently of the Tradier
governor's daily-trade and exposure caps — same intent, separate
execution discipline under the mirror's own MAX_POSITIONS / buying_power
constraints. (The scanners never emit a standalone kind="signal", so
"intent" must be read from fired+blocked.)

Nothing in the Tradier track is touched; this only reads its log.

PAPER ONLY — refuses to run against a live Alpaca base.

Run: .venv\\Scripts\\python.exe daemon\\alpaca_mirror.py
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

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from alpaca import Alpaca  # noqa: E402

LOGS = ROOT / "logs"
SIGNALS = LOGS / "signals.jsonl"
SEEN_PATH = LOGS / ".alpaca_mirror_seen.json"
DECISIONS = LOGS / "alpaca_decisions.jsonl"
ET = ZoneInfo("America/New_York")

POLL_MINUTES = 5
POSITION_PCT = 0.10      # of equity per mirrored entry
STOP_PCT = 0.08          # exit if unrealized return <= -8%
TAKE_PCT = 0.15          # exit if unrealized return >= +15%
MAX_POSITIONS = 8


def in_market_hours() -> bool:
    now = datetime.now(ET)
    if now.weekday() >= 5:
        return False
    from datetime import time as dtime
    return dtime(9, 30) <= now.time() <= dtime(16, 0)


def load_seen() -> set[str]:
    if SEEN_PATH.exists():
        try:
            return set(json.loads(SEEN_PATH.read_text()))
        except Exception:
            pass
    return set()


def save_seen(seen: set[str]) -> None:
    if len(seen) > 5000:
        seen = set(list(seen)[-5000:])
    SEEN_PATH.write_text(json.dumps(sorted(seen)))


def signaled_buys() -> list[dict]:
    """Autonomous-track buy INTENT from the shared decision log.

    The real Tradier buy intent is every attempt the executor made:
    kind='fired' (governor allowed + executed) plus kind='blocked'
    (governor rejected for a cap / cooldown / exposure reason). Together
    they are the full pre-governor intent set. The scanners never emit a
    standalone kind='signal', so mirroring intent means mirroring these.
    The Alpaca track then applies its OWN MAX_POSITIONS / sizing rather
    than the Tradier governor's caps.
    """
    if not SIGNALS.exists():
        return []
    out = []
    for line in SIGNALS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("kind") not in ("blocked", "fired"):
            continue
        if (r.get("side") or "buy").lower() != "buy":
            continue
        if r.get("ticker"):
            out.append(r)
    return out


def fire_key(r: dict) -> str:
    return f"{r.get('ticker')}|{r.get('ts')}"


def log_decision(**fields) -> None:
    fields["ts"] = time.time()
    try:
        with DECISIONS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(fields) + "\n")
    except Exception:
        pass


def mirror_entries(alp: Alpaca, seen: set[str]) -> int:
    placed = 0
    try:
        held = {p["symbol"].upper() for p in alp.positions()}
        acct = alp.account()
        equity = float(acct.get("equity", 0))
        buying_power = float(acct.get("buying_power", 0))
    except Exception as e:
        print(f"[MIRROR] account/positions err: {e}", file=sys.stderr)
        return 0

    notional = round(equity * POSITION_PCT, 2)
    for r in signaled_buys():
        k = fire_key(r)
        if k in seen:
            continue
        seen.add(k)                       # mark regardless of outcome
        ticker = r["ticker"].upper()
        if ticker in held:
            log_decision(action="skip", ticker=ticker, reason="already held")
            continue
        if len(held) >= MAX_POSITIONS:
            log_decision(action="skip", ticker=ticker,
                         reason="max positions")
            continue
        if notional < 1.0 or notional > buying_power:
            log_decision(action="skip", ticker=ticker,
                         reason=f"insufficient bp ({buying_power:.2f})")
            continue
        try:
            o = alp.place_order(ticker, "buy", notional=notional)
        except Exception as e:
            print(f"[MIRROR] {ticker} order err: {e}", file=sys.stderr)
            log_decision(action="error", ticker=ticker, reason=str(e)[:200])
            continue
        held.add(ticker)
        buying_power -= notional
        placed += 1
        print(f"[MIRROR ENTRY] {ticker} ${notional:.2f} notional "
              f"order={o.get('id')}")
        log_decision(action="entry", ticker=ticker, notional=notional,
                     order_id=o.get("id"), status=o.get("status"),
                     mirrors=k)
    return placed


def manage_exits(alp: Alpaca) -> int:
    exited = 0
    try:
        positions = alp.positions()
    except Exception as e:
        print(f"[MIRROR] positions err: {e}", file=sys.stderr)
        return 0
    for p in positions:
        try:
            plpc = float(p.get("unrealized_plpc"))
        except (TypeError, ValueError):
            continue
        reason = None
        if plpc <= -STOP_PCT:
            reason = "stop"
        elif plpc >= TAKE_PCT:
            reason = "take"
        if not reason:
            continue
        sym = p.get("symbol", "")
        try:
            alp.close_position(sym)
        except Exception as e:
            print(f"[MIRROR] {sym} close err: {e}", file=sys.stderr)
            continue
        exited += 1
        print(f"[MIRROR EXIT] {sym} {reason} "
              f"plpc={plpc*100:.1f}% pl=${p.get('unrealized_pl')}")
        log_decision(action="exit", ticker=sym, reason=reason,
                     qty=p.get("qty"), avg_entry=p.get("avg_entry_price"),
                     exit_pl=p.get("unrealized_pl"), exit_plpc=round(plpc, 4))
    return exited


def main() -> int:
    try:
        alp = Alpaca()
    except RuntimeError as e:
        print(f"[BOOT FATAL] {e}")
        return 1
    if not alp.cfg.is_paper:
        print("[BOOT REFUSE] alpaca_mirror only runs against the paper base.")
        return 2

    # Cold start: seed seen with every existing signal so the mirror only
    # acts on scanner signals that happen AFTER it starts.
    seen = load_seen()
    if not seen:
        seen = {fire_key(r) for r in signaled_buys()}
        save_seen(seen)
        print(f"[BOOT] alpaca_mirror — seeded {len(seen)} prior buy-intents "
              f"(will mirror only new ones).")
    else:
        print(f"[BOOT] alpaca_mirror — {len(seen)} signals already seen.")

    while True:
        if not in_market_hours():
            time.sleep(300)
            continue
        try:
            entries = mirror_entries(alp, seen)
            exits = manage_exits(alp)
            save_seen(seen)
            if entries or exits:
                print(f"[MIRROR CYCLE] entries={entries} exits={exits}")
        except Exception as e:
            print(f"[MIRROR ERR] {e}", file=sys.stderr)
        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
