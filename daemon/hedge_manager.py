"""Defensive hedge manager — the system's only non-long capability.

Womack, PEAD and news-event all open longs. In a selloff the autonomous
agent could otherwise only sit in cash. This daemon adds a defensive leg:
when the paper account draws down past a threshold from its intraday
high-water mark, it buys an inverse ETF (default SH, ProShares Short
S&P 500, -1x) sized as a fraction of current long exposure. The hedge is
sold back when the drawdown recovers, or when no longs remain.

Trigger is a deterministic portfolio-drawdown rule — not a VIX/regime
model — so it needs no extra data feed beyond account equity already on
hand.

Sandbox-only. No Telegram (Tradier autonomous track). One hedge at a time;
hedge_fraction caps its size, so it does not route through the long-side
governor (whose kill-switch / exposure caps would wrongly block a
risk-reducing trade).

Run: .venv\\Scripts\\python.exe daemon\\hedge_manager.py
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from tradier import Tradier, TradierConfig  # noqa: E402

CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
STATE_PATH = LOGS / ".hedge_state.json"
DECISIONS = LOGS / "decisions.jsonl"
ET = ZoneInfo("America/New_York")


def load_cfg() -> dict:
    return yaml.safe_load((CONFIG / "hedge.yaml").read_text())


def in_market_hours() -> bool:
    now = datetime.now(ET)
    if now.weekday() >= 5:
        return False
    return dtime(9, 30) <= now.time() <= dtime(16, 0)


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            pass
    return {}


def save_state(s: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(s, indent=2))


def append_decision(d: dict) -> None:
    DECISIONS.parent.mkdir(parents=True, exist_ok=True)
    with DECISIONS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(d) + "\n")


def fetch_positions(client: Tradier) -> dict[str, float]:
    pos = client.positions().get("positions")
    out: dict[str, float] = {}
    if pos and pos != "null":
        items = pos.get("position", [])
        if isinstance(items, dict):
            items = [items]
        for p in items:
            sym = (p.get("symbol") or "").upper()
            qty = float(p.get("quantity", 0))
            if sym:
                out[sym] = out.get(sym, 0.0) + qty
    return out


def _open_hedge(client: Tradier, instrument: str, long_mv: float,
                fraction: float, drawdown: float) -> None:
    price = client.quote(instrument)
    if not price or price <= 0:
        print(f"[HEDGE] no quote for {instrument}, skip")
        return
    qty = int((long_mv * fraction) // price)
    if qty < 1:
        print(f"[HEDGE] sized <1 share (long_mv={long_mv:.0f}), skip")
        return
    try:
        resp = client.place_order(instrument, "buy", qty,
                                   order_type="market", duration="day")
    except Exception as e:
        print(f"[HEDGE] buy failed: {e}", file=sys.stderr)
        return
    print(f"[HEDGE OPEN] {instrument} x{qty} @ ~{price:.2f} "
          f"(drawdown {drawdown*100:.2f}%)")
    append_decision({
        "ts": time.time(), "track": "tradier", "env": "SANDBOX",
        "ticker": instrument, "side": "buy", "qty": qty,
        "limit_price": price,
        "thesis": f"hedge: account drawdown {drawdown*100:.2f}% from "
                  f"intraday high — defensive {instrument}",
        "order_class": "equity", "tradier_response": resp,
    })


def _close_hedge(client: Tradier, instrument: str, qty: int,
                 drawdown: float, reason: str) -> None:
    try:
        resp = client.place_order(instrument, "sell", qty,
                                   order_type="market", duration="day")
    except Exception as e:
        print(f"[HEDGE] sell failed: {e}", file=sys.stderr)
        return
    print(f"[HEDGE CLOSE] {instrument} x{qty} — {reason} "
          f"(drawdown {drawdown*100:.2f}%)")
    append_decision({
        "ts": time.time(), "track": "tradier", "env": "SANDBOX",
        "ticker": instrument, "side": "sell", "qty": qty,
        "thesis": f"hedge: closed — {reason} "
                  f"(drawdown {drawdown*100:.2f}%)",
        "order_class": "equity", "tradier_response": resp,
    })


def cycle(client: Tradier, cfg: dict) -> None:
    instrument = cfg.get("instrument", "SH").upper()
    trigger = cfg["trigger_drawdown_pct"]
    recover = cfg["recover_pct"]
    fraction = cfg["hedge_fraction"]

    bal = client.balances().get("balances", {})
    equity = float(bal.get("total_equity", 0))
    market_value = float(bal.get("market_value", 0))
    if equity <= 0:
        print("[HEDGE] zero equity, skip")
        return

    positions = fetch_positions(client)
    held_hedge = positions.get(instrument, 0.0)
    non_hedge_longs = {s: q for s, q in positions.items()
                       if s != instrument and q > 0}

    state = load_state()
    today = datetime.now(ET).strftime("%Y-%m-%d")
    if state.get("date") != today:
        state = {"date": today, "high_water": equity}
    if equity > state.get("high_water", 0):
        state["high_water"] = equity
    hwm = state["high_water"]
    drawdown = (equity - hwm) / hwm if hwm > 0 else 0.0
    save_state(state)

    if held_hedge > 0:
        recovered = drawdown >= -recover
        longs_gone = not non_hedge_longs
        if recovered or longs_gone:
            reason = ("drawdown recovered" if recovered
                      else "no longs left to hedge")
            _close_hedge(client, instrument, int(held_hedge),
                         drawdown, reason)
        else:
            print(f"[HEDGE] holding {instrument} x{int(held_hedge)} "
                  f"(drawdown {drawdown*100:.2f}%)")
        return

    if drawdown <= -trigger and non_hedge_longs and market_value > 0:
        _open_hedge(client, instrument, market_value, fraction, drawdown)
    else:
        print(f"[HEDGE] flat — drawdown {drawdown*100:.2f}% "
              f"(trigger -{trigger*100:.1f}%, longs={len(non_hedge_longs)})")


def main() -> int:
    try:
        cfg_t = TradierConfig.from_env()
        client = Tradier(cfg_t)
    except RuntimeError as e:
        print(f"[BOOT FATAL] Tradier: {e}")
        return 1
    if not cfg_t.is_sandbox:
        print("[BOOT REFUSE] hedge_manager only runs in sandbox.")
        return 2

    cfg = load_cfg()
    print(f"[BOOT] hedge_manager — instrument={cfg.get('instrument', 'SH')} "
          f"trigger={cfg['trigger_drawdown_pct']*100:.1f}% "
          f"recover={cfg['recover_pct']*100:.1f}% "
          f"fraction={cfg['hedge_fraction']}")

    while True:
        try:
            cfg = load_cfg()
        except Exception as e:
            print(f"[HEDGE CFG ERR] {e}", file=sys.stderr)
            time.sleep(300)
            continue
        if not cfg.get("enabled", True) or not in_market_hours():
            time.sleep(300)
            continue
        try:
            cycle(client, cfg)
        except Exception as e:
            print(f"[HEDGE ERR] {e}", file=sys.stderr)
        time.sleep(cfg.get("poll_minutes", 5) * 60)


if __name__ == "__main__":
    sys.exit(main())
