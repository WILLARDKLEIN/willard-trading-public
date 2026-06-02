"""Womack scanner daemon.

Polls S&P 500 universe via Finnhub for analyst recommendations + price targets.
Diffs against `logs/womack_state.json` snapshot. On signal: gate by 20D SMA,
size position via ATR, stage Tradier OTOCO via existing executor + governor.

Cadence: every WOMACK_POLL_MINUTES (default 45). Each cycle scans the full
universe. With 500 tickers × 2 Finnhub calls (recommendations + price-target)
= 1000 calls. At 60/min free tier that's ~17 min per cycle. Sleep balance to
keep us under daily fair-use.

Cold-start: first scan = seed only (cold_start_silent=true).
Production-gated: refuses to submit if Tradier env != sandbox.

Run: .venv\\Scripts\\python.exe daemon\\scanner_womack.py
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

import decision_log  # noqa: E402
from executor import auto_submit, stage_tradier_order  # noqa: E402
from governor import Governor  # noqa: E402
from news import NewsClient  # noqa: E402
from strategy_womack import (Signal, WomackParams, WomackState,  # noqa: E402
                              compute_bracket, evaluate, size_position)
from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
SECRETS = ROOT / "secrets" / ".env"

ET = ZoneInfo("America/New_York")
WOMACK_POLL_MINUTES = 60  # Russell 1000 = ~1000 tickers x 1.1s = ~18min loop
INTER_CALL_SLEEP = 1.1  # ~55 calls/min, under Finnhub free limit
SCAN_DURING_HOURS_ONLY = True


def load_universe() -> list[str]:
    path = CONFIG / "universe_russell1000.txt"
    if not path.exists():
        return []
    tickers: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            tickers.append(line.upper())
    return tickers


def load_params() -> WomackParams:
    path = CONFIG / "strategy_womack.yaml"
    raw = yaml.safe_load(path.read_text())
    return WomackParams.from_yaml(raw)


def in_scan_window() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    t = now_et.time()
    from datetime import time as dtime
    return dtime(6, 0) <= t <= dtime(17, 0)


def get_held_tickers(tradier_client: Tradier) -> set[str]:
    try:
        data = tradier_client.positions()
    except Exception as e:
        print(f"[WOMACK] positions fetch err: {e}", file=sys.stderr)
        return set()
    pos = data.get("positions")
    if not pos or pos == "null":
        return set()
    items = pos.get("position", [])
    if isinstance(items, dict):
        items = [items]
    return {p.get("symbol", "").upper() for p in items if p.get("symbol")}


def fire_signal(signal: Signal, tradier_client: Tradier, governor: Governor,
                params: WomackParams) -> dict:
    """Stage + auto-submit Tradier order for a triggered signal."""
    try:
        balances = tradier_client.balances()["balances"]
        equity = float(balances.get("total_equity", 0))
    except Exception as e:
        return {"ok": False, "message": f"balance fetch err: {e}"}

    if equity <= 0:
        return {"ok": False, "message": "zero equity"}

    qty = size_position(equity, signal.price, signal.atr_14, params)
    entry, stop, take = compute_bracket(signal.price, signal.atr_14, params)

    thesis = (f"Womack: {'; '.join(signal.reasons)} | "
                f"price {signal.price:.2f} vs 20SMA {signal.sma_20:.2f} | "
                f"ATR {signal.atr_14:.2f} | score {signal.score:.2f}")

    record = stage_tradier_order(
        LOGS,
        ticker=signal.ticker,
        kind="dip_buy",     # treated same as dip_buy for executor sizing path
        price=signal.price,
        trigger=signal.price,
        thesis=thesis,
        stop_pct=params.stop_atr_mult * signal.atr_14 / max(signal.price, 0.01),
        take_pct=params.take_atr_mult * signal.atr_14 / max(signal.price, 0.01),
    )

    # Overwrite executor's default sizing with ATR-based.
    record["qty"] = qty
    record["limit_price"] = entry
    record["stop_price"] = stop
    record["take_price"] = take
    record["summary"] = (f"BUY {qty} {signal.ticker} @ limit {entry:.2f} "
                          f"(stop {stop:.2f} / take {take:.2f}) [WOMACK]")
    # persist the override
    pending_path = LOGS / "tradier_pending.jsonl"
    records: list[dict] = []
    if pending_path.exists():
        for line in pending_path.read_text(encoding="utf-8").strip().split("\n"):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except Exception:
                    pass
    for r in records:
        if r["order_id"] == record["order_id"]:
            r.update(record)
    with pending_path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")

    return auto_submit(LOGS, record["order_id"], tradier_client, governor)


def main() -> int:
    load_dotenv(SECRETS)

    try:
        news_client = NewsClient()
    except RuntimeError as e:
        print(f"[BOOT FATAL] Finnhub: {e}")
        return 1

    try:
        cfg = TradierConfig.from_env()
        tradier_client = Tradier(cfg)
    except RuntimeError as e:
        print(f"[BOOT FATAL] Tradier: {e}")
        return 1

    if not cfg.is_sandbox:
        print("[BOOT REFUSE] Womack scanner only allowed in SANDBOX env.")
        return 2

    governor_cfg = yaml.safe_load((CONFIG / "governor.yaml").read_text())
    governor = Governor(governor_cfg, LOGS / "governor_state.json")

    params = load_params()
    universe = load_universe()
    state = WomackState(LOGS / "womack_state.json")

    try:
        tg = TelegramBot()
    except RuntimeError:
        tg = None

    print(f"[BOOT] Womack scanner: {len(universe)} tickers in universe.")
    print(f"[BOOT] params: {params}")
    print(f"[BOOT] state cache: {len(state.tickers)} previously-seen tickers.")

    cold_start = len(state.tickers) == 0
    if cold_start:
        print("[BOOT] cold start — first cycle seeds state silently.")

    while True:
        if SCAN_DURING_HOURS_ONLY and not in_scan_window():
            print(f"[{datetime.now(ET).strftime('%H:%M')}] outside scan window, sleeping 10 min")
            time.sleep(600)
            continue

        held = get_held_tickers(tradier_client)
        fires_this_cycle = 0
        signals_evaluated = 0
        errors = 0

        for i, ticker in enumerate(universe):
            try:
                signal = evaluate(ticker, news_client, tradier_client,
                                    state, params, held)
                signals_evaluated += 1
            except Exception as e:
                print(f"[WOMACK ERR] {ticker}: {e}", file=sys.stderr)
                errors += 1
                signal = None

            if signal is not None and not cold_start:
                decision_log.record("womack", "signal",
                                    ticker=signal.ticker, side="buy",
                                    score=round(signal.score, 2))
                print(f"[WOMACK SIGNAL] {ticker} score={signal.score:.2f} "
                       f"reasons={signal.reasons}")
                result = fire_signal(signal, tradier_client, governor, params)
                fires_this_cycle += 1
                if result.get("ok"):
                    print(f"[WOMACK EXEC] {ticker}: {result['message']}")
                else:
                    print(f"[WOMACK BLOCK] {ticker}: {result['message']}")

            time.sleep(INTER_CALL_SLEEP)
            if i % 50 == 0 and i > 0:
                state.save()
                print(f"[WOMACK] checkpoint {i}/{len(universe)} "
                       f"signals={fires_this_cycle} errors={errors}")

        state.save()
        cold_start = False
        print(f"[WOMACK CYCLE DONE] evaluated={signals_evaluated} "
               f"fires={fires_this_cycle} errors={errors} "
               f"sleep {WOMACK_POLL_MINUTES}m")
        decision_log.record("womack", "cycle", evaluated=signals_evaluated,
                            fires=fires_this_cycle, errors=errors,
                            universe=len(universe))
        time.sleep(WOMACK_POLL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
