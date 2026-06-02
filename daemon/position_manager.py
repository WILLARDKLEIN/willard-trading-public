"""Position manager — enforces hold_days_max + EOD cleanup for Track A.

Runs every CYCLE_MINUTES. Per cycle:
  1. Pull open Tradier sandbox positions
  2. For each, look up entry timestamp from decisions.jsonl
  3. If held >= hold_days_max business days, cancel any pending child OCO legs
     then market-sell the position
  4. At 15:55 ET (5 min before close), optionally flatten ALL positions
     beyond hold_days_max (configurable via FLATTEN_AT_EOD)

Tradier OTOCO doesn't auto-cancel child OCO legs when parent fills; legs sit
until EOD or until filled. This daemon proactively cancels stale legs too.

Run: .venv\\Scripts\\python.exe daemon\\position_manager.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, time as dtime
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

from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

LOGS = ROOT / "logs"
ET = ZoneInfo("America/New_York")
CYCLE_MINUTES = 5
DEFAULT_HOLD_DAYS_MAX = 5
FLATTEN_AT_EOD_AFTER_HOLD = True


def business_days_between(start_unix: float, end_unix: float) -> int:
    start = datetime.fromtimestamp(start_unix, ET).date()
    end = datetime.fromtimestamp(end_unix, ET).date()
    if end < start:
        return 0
    days = 0
    d = start
    while d < end:
        d = d + timedelta(days=1)
        if d.weekday() < 5:
            days += 1
    return days


def get_open_positions(client: Tradier) -> list[dict]:
    try:
        data = client.positions()
    except Exception:
        return []
    pos = data.get("positions")
    if not pos or pos == "null":
        return []
    items = pos.get("position", [])
    if isinstance(items, dict):
        items = [items]
    return items


def find_entry_ts(ticker: str) -> float | None:
    """Find most recent BUY for this ticker in decisions.jsonl."""
    p = LOGS / "decisions.jsonl"
    if not p.exists():
        return None
    latest_ts = None
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if (r.get("ticker", "").upper() == ticker.upper()
                and r.get("side") == "buy"
                and r.get("track") == "tradier"):
            ts = r.get("ts")
            if ts and (latest_ts is None or ts > latest_ts):
                latest_ts = ts
    return latest_ts


def cancel_pending_orders_for_ticker(client: Tradier, ticker: str) -> int:
    """Cancel any open Tradier orders matching this symbol."""
    try:
        data = client.orders()
    except Exception:
        return 0
    orders = data.get("orders")
    if not orders or orders == "null":
        return 0
    items = orders.get("order", [])
    if isinstance(items, dict):
        items = [items]
    cancelled = 0
    for o in items:
        if (o.get("symbol", "").upper() == ticker.upper()
                and o.get("status") in ("open", "held", "pending")):
            try:
                client.cancel_order(o["id"])
                cancelled += 1
            except Exception:
                pass
    return cancelled


def market_sell(client: Tradier, ticker: str, qty: int) -> dict:
    return client.place_order(symbol=ticker, side="sell", qty=qty,
                                order_type="market", duration="day")


def log_close(ticker: str, qty: int, reason: str, response: dict) -> None:
    rec = {
        "ts": time.time(),
        "order_id": f"pm_{int(time.time())}",
        "track": "tradier",
        "ticker": ticker.upper(),
        "side": "sell",
        "qty": qty,
        "thesis": f"position_manager close: {reason}",
        "kind": "close",
        "tradier_response": response,
    }
    p = LOGS / "decisions.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def is_eod_window() -> bool:
    return datetime.now(ET).time() >= dtime(15, 55)


# Per-ticker per-day dedupe. Tradier sandbox quirk: market_sell returns OK
# but the position is not decremented in the book, so the hold-days rule
# re-fires every 5-min cycle and spams Telegram. Cap to one attempt per
# ticker per ET date; reset on daemon restart.
_CLOSE_ATTEMPTED: dict[str, str] = {}  # ticker -> YYYY-MM-DD (ET)


def _already_attempted_today(ticker: str) -> bool:
    today = datetime.now(ET).strftime("%Y-%m-%d")
    return _CLOSE_ATTEMPTED.get(ticker) == today


def _mark_attempted(ticker: str) -> None:
    today = datetime.now(ET).strftime("%Y-%m-%d")
    # Drop stale entries so the dict does not grow unbounded.
    for k in [k for k, v in _CLOSE_ATTEMPTED.items() if v != today]:
        del _CLOSE_ATTEMPTED[k]
    _CLOSE_ATTEMPTED[ticker] = today


def cycle(client: Tradier, tg: TelegramBot | None,
            hold_days_max: int) -> None:
    positions = get_open_positions(client)
    if not positions:
        return

    now = time.time()
    closes: list[str] = []
    for p in positions:
        ticker = p.get("symbol", "").upper()
        qty = int(float(p.get("quantity", 0)))
        if qty <= 0:
            continue

        entry_ts = find_entry_ts(ticker)
        if entry_ts is None:
            print(f"[POSMGR] {ticker} qty={qty}: no entry record")
            continue

        days_held = business_days_between(entry_ts, now)

        should_close = False
        reason = ""
        if days_held >= hold_days_max:
            should_close = True
            reason = f"held {days_held} biz days >= max {hold_days_max}"
        elif FLATTEN_AT_EOD_AFTER_HOLD and is_eod_window() and days_held >= hold_days_max - 1:
            should_close = True
            reason = f"EOD flatten on day {days_held}"

        if not should_close:
            print(f"[POSMGR] {ticker} qty={qty} held={days_held}d — keep")
            continue

        if _already_attempted_today(ticker):
            # Already submitted a close today; sandbox just hasn't
            # decremented the book. Skip silently to avoid Telegram spam.
            continue

        print(f"[POSMGR CLOSE] {ticker} qty={qty} — {reason}")
        cancelled = cancel_pending_orders_for_ticker(client, ticker)
        try:
            resp = market_sell(client, ticker, qty)
            log_close(ticker, qty, reason, resp)
            _mark_attempted(ticker)
            closes.append(f"{ticker} x{qty} ({reason}, cancelled {cancelled} legs)")
        except Exception as e:
            print(f"[POSMGR ERR] {ticker} close failed: {e}", file=sys.stderr)

    if closes and tg:
        tg.send_text("🧮 Position manager closed:\n" + "\n".join(closes),
                      markdown=False)


def main() -> int:
    try:
        cfg = TradierConfig.from_env()
        client = Tradier(cfg)
    except RuntimeError as e:
        print(f"[BOOT FATAL] {e}")
        return 1
    if not cfg.is_sandbox:
        print("[BOOT REFUSE] position manager only in sandbox.")
        return 2

    import yaml as _yaml
    try:
        womack_cfg = _yaml.safe_load((ROOT / "config" / "strategy_womack.yaml").read_text())
        hold_days_max = int(womack_cfg.get("hold_days_max", DEFAULT_HOLD_DAYS_MAX))
    except Exception:
        hold_days_max = DEFAULT_HOLD_DAYS_MAX

    try:
        tg = TelegramBot()
    except RuntimeError:
        tg = None

    print(f"[BOOT] position manager. hold_days_max={hold_days_max} "
           f"cycle={CYCLE_MINUTES}m")

    while True:
        now_et = datetime.now(ET)
        if now_et.weekday() >= 5 or now_et.time() < dtime(9, 30) or now_et.time() > dtime(16, 5):
            time.sleep(300)
            continue
        try:
            cycle(client, tg, hold_days_max)
        except Exception as e:
            print(f"[POSMGR CYCLE ERR] {e}", file=sys.stderr)
        time.sleep(CYCLE_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
