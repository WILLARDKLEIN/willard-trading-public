"""Two-track adaptive market monitor.

Track A (Tradier autonomous):
    Reads `config/watchlist_tradier.yaml`. On trigger hit, stages an order
    and asks the Governor whether to submit. If allowed, fires OTOCO
    bracket via Tradier and notifies Telegram (info FYI, no buttons).

Track B (Webull suggestion):
    Reads `config/watchlist_webull.yaml`. On trigger hit, stages a
    suggestion and sends to Telegram with LOGGED / SKIPPED buttons. User
    executes manually in Webull and taps a button to journal.

Price source for both tracks: Tradier sandbox quotes (live, free in sandbox).

Run: .venv\\Scripts\\python.exe daemon\\monitor.py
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

from executor import (auto_submit, latest_suggestion_for_kind,
                        stage_tradier_order, stage_webull_suggestion)
from governor import Governor
from heat import classify, load_bands
from telegram_bot import TelegramBot
from tradier import Tradier, TradierConfig

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
SECRETS = ROOT / "secrets" / ".env"
ALERT_STATE_PATH = LOGS / ".alert_armed.json"
REARM_PCT = 0.01  # price must move 1% past trigger to re-arm

ET = ZoneInfo("America/New_York")


def _load_alert_state() -> dict:
    if not ALERT_STATE_PATH.exists():
        return {}
    try:
        return json.loads(ALERT_STATE_PATH.read_text())
    except Exception:
        return {}


def _save_alert_state(state: dict) -> None:
    ALERT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ALERT_STATE_PATH.write_text(json.dumps(state))


def _today_et() -> str:
    return datetime.now(ET).strftime("%Y-%m-%d")


def _update_armed(state: dict, key: str, price: float, trigger: float,
                   kind: str) -> dict:
    """Re-arm when price retraces past trigger by REARM_PCT (= new setup)."""
    rec = state.setdefault(key, {"armed": True, "last_fired_ts": 0,
                                   "last_fired_date": ""})
    if kind in ("dip_buy", "bounce") and price > trigger * (1 + REARM_PCT):
        if not rec.get("armed"):
            rec["armed"] = True
    elif kind == "profit_take" and price < trigger * (1 - REARM_PCT):
        if not rec.get("armed"):
            rec["armed"] = True
    return rec


def _webull_alert_blocked(state: dict, key: str, ticker: str,
                            kind: str) -> tuple[bool, str]:
    rec = state.get(key, {})
    today = _today_et()
    # Same-day: if a prior suggestion exists for this ticker:kind, don't re-ping.
    # User must explicitly act (logged/skipped/rejected) OR price must re-arm
    # (move past trigger by REARM_PCT and dip again) to fire a fresh one.
    last = latest_suggestion_for_kind(LOGS, ticker, kind)
    if last:
        try:
            sugg_date = datetime.fromtimestamp(last["ts"], tz=ET).strftime("%Y-%m-%d")
            if sugg_date == today:
                status = last.get("status", "?")
                if status in ("logged", "skipped", "rejected", "submitted"):
                    return True, f"already {status} today"
                if status == "staged" and not rec.get("armed", True):
                    return True, "pending suggestion already sent today"
        except Exception:
            pass
    if not rec.get("armed", True):
        return True, "disarmed — awaiting re-setup"
    return False, "ok"


def load_yaml(name: str) -> dict:
    with (CONFIG / name).open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def in_market_hours(thresholds: dict) -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    open_t = parse_hhmm(thresholds["market_open"])
    close_t = parse_hhmm(thresholds["market_close"])
    return open_t <= now_et.time() <= close_t


def in_first_15min(thresholds: dict) -> bool:
    now_et = datetime.now(ET).time()
    open_t = parse_hhmm(thresholds["market_open"])
    cutoff = dtime(open_t.hour, open_t.minute + 15)
    return open_t <= now_et < cutoff


def evaluate(kind: str, price: float, trigger: float, rules: dict,
              thresholds: dict) -> tuple[bool, str]:
    """Return (fire, reason)."""
    if kind in ("dip_buy", "bounce"):
        if price > trigger:
            return False, "above trigger"
        chase_cap = trigger * (1 - rules["hard_rules"]["max_chase_above_trigger_pct"])
        if price < chase_cap:
            return False, f"too far below trigger ({price:.2f} < {chase_cap:.2f})"
        if rules["hard_rules"]["no_trade_first_15min"] and in_first_15min(thresholds):
            return False, "first 15min suppressed"
        return True, f"price {price:.2f} <= trigger {trigger:.2f}"
    if kind == "profit_take":
        if price >= trigger:
            return True, f"price {price:.2f} >= target {trigger:.2f}"
        return False, "below target"
    return False, "unknown kind"


def build_targets(watchlist: dict, default_kind_only: bool = False) -> list[dict]:
    targets: list[dict] = []
    for kind in ("dip_buy", "bounce", "profit_take"):
        for entry in watchlist.get(kind, []):
            targets.append({"kind": kind, **entry, "next_poll": 0.0})
    return targets


def fetch_prices_batch(client: Tradier, tickers: list[str]) -> dict[str, float]:
    if not tickers:
        return {}
    try:
        data = client.quotes(tickers)
        quotes = data.get("quotes", {}).get("quote", [])
        if isinstance(quotes, dict):
            quotes = [quotes]
        out: dict[str, float] = {}
        for q in quotes:
            sym = q.get("symbol")
            px = q.get("last") or q.get("ask") or q.get("bid")
            if sym and px is not None:
                out[sym] = float(px)
        return out
    except Exception as e:
        print(f"[BATCH FETCH ERR] {e}", file=sys.stderr)
        return {}


def format_alert(track: str, kind: str, ticker: str, price: float,
                  trigger: float, record: dict, meta: dict) -> tuple[str, str]:
    title_prefix = "🤖 [TRADIER]" if track == "tradier" else "💡 [WEBULL]"
    if kind == "dip_buy":
        title = f"{title_prefix} DIP BUY — {ticker} @ {price:.2f}"
    elif kind == "bounce":
        title = f"{title_prefix} BOUNCE — {ticker} @ {price:.2f}"
    elif kind == "profit_take":
        title = f"{title_prefix} TRIM — {ticker} @ {price:.2f}"
    else:
        title = f"{title_prefix} {kind.upper()} — {ticker} @ {price:.2f}"

    body = (
        f"Trigger {trigger:.2f} hit.\n"
        f"Thesis: {meta.get('thesis', '?')}\n\n"
        f"`{record['order_id']}`\n"
        f"{record['summary']}"
    )
    if track == "webull":
        body += "\n\nExecute in Webull → tap LOGGED here."
    return title, body


def _yaml_mtime(name: str) -> float:
    p = CONFIG / name
    return p.stat().st_mtime if p.exists() else 0.0


def main() -> int:
    load_dotenv(SECRETS)

    watchlist_webull = load_yaml("watchlist_webull.yaml")
    watchlist_tradier = load_yaml("watchlist_tradier.yaml")
    webull_mtime = _yaml_mtime("watchlist_webull.yaml")
    tradier_mtime = _yaml_mtime("watchlist_tradier.yaml")
    thresholds = load_yaml("thresholds.yaml")
    rules = load_yaml("rules.yaml")
    governor_cfg = load_yaml("governor.yaml")

    bands = load_bands(thresholds)

    try:
        tradier_cfg = TradierConfig.from_env()
        client = Tradier(tradier_cfg)
        env_label = "SANDBOX" if tradier_cfg.is_sandbox else "PRODUCTION"
        print(f"[BOOT] Tradier client wired ({env_label}).")
    except RuntimeError as e:
        print(f"[BOOT FATAL] Tradier required for quotes: {e}")
        return 1

    try:
        tg = TelegramBot()
        print(f"[BOOT] Telegram wired, chat_id={tg.cfg.chat_id}")
    except RuntimeError as e:
        print(f"[BOOT] Telegram disabled: {e}")
        tg = None

    governor = Governor(governor_cfg, LOGS / "governor_state.json")
    alert_state = _load_alert_state()

    webull_targets = build_targets(watchlist_webull)
    tradier_targets_preview = build_targets(watchlist_tradier)
    today_et = _today_et()
    seeded = 0
    for kind_targets, track in ((webull_targets, "webull"),
                                  (tradier_targets_preview, "tradier")):
        for t in kind_targets:
            key = f"{track}:{t['ticker']}:{t['kind']}"
            if key in alert_state:
                continue
            last = latest_suggestion_for_kind(LOGS, t["ticker"], t["kind"])
            if not last:
                continue
            try:
                sugg_date = datetime.fromtimestamp(last["ts"], tz=ET).strftime("%Y-%m-%d")
            except Exception:
                continue
            if sugg_date == today_et:
                alert_state[key] = {"armed": False, "last_fired_ts": last["ts"],
                                       "last_fired_date": today_et}
                seeded += 1
    if seeded:
        _save_alert_state(alert_state)
        print(f"[BOOT] alert_state seeded {seeded} same-day pre-disarmed key(s)")
    tradier_targets = build_targets(watchlist_tradier)
    all_targets = (
        [{"track": "webull", **t} for t in webull_targets]
        + [{"track": "tradier", **t} for t in tradier_targets]
    )
    print(f"[BOOT] {len(webull_targets)} Webull targets, "
           f"{len(tradier_targets)} Tradier targets.")

    while True:
        if not in_market_hours(thresholds):
            time.sleep(60)
            continue

        new_webull_mtime = _yaml_mtime("watchlist_webull.yaml")
        new_tradier_mtime = _yaml_mtime("watchlist_tradier.yaml")
        if new_webull_mtime != webull_mtime or new_tradier_mtime != tradier_mtime:
            print(f"[HOT-RELOAD] watchlist YAML changed, re-reading")
            try:
                watchlist_webull = load_yaml("watchlist_webull.yaml")
                watchlist_tradier = load_yaml("watchlist_tradier.yaml")
                webull_mtime = new_webull_mtime
                tradier_mtime = new_tradier_mtime
                webull_targets = build_targets(watchlist_webull)
                tradier_targets = build_targets(watchlist_tradier)
                all_targets = (
                    [{"track": "webull", **t} for t in webull_targets]
                    + [{"track": "tradier", **t} for t in tradier_targets]
                )
                print(f"[HOT-RELOAD] {len(webull_targets)} Webull + "
                       f"{len(tradier_targets)} Tradier targets active")
            except Exception as e:
                print(f"[HOT-RELOAD ERR] {e} — keeping previous watchlist")

        now = time.time()
        due = [t for t in all_targets if now >= t["next_poll"]]
        if not due:
            time.sleep(2)
            continue

        unique_symbols = list({t["ticker"] for t in due})
        prices = fetch_prices_batch(client, unique_symbols)

        state_path = LOGS / "state.json"
        try:
            state: dict = json.loads(state_path.read_text())
            if not isinstance(state, dict) or "tickers" not in state:
                state = {"ts": now, "tickers": {}}
        except Exception:
            state = {"ts": now, "tickers": {}}
        state["ts"] = now

        for t in due:
            price = prices.get(t["ticker"])
            if price is None:
                t["next_poll"] = now + 60
                continue

            band = classify(price, t["trigger"], bands)
            t["next_poll"] = now + band.poll_seconds
            state["tickers"][f"{t['track']}:{t['ticker']}:{t['kind']}"] = {
                "price": price,
                "trigger": t["trigger"],
                "heat": band.name,
                "next_poll_in_s": band.poll_seconds,
            }

            armed_key = f"{t['track']}:{t['ticker']}:{t['kind']}"
            _update_armed(alert_state, armed_key, price, t["trigger"],
                           t["kind"])

            fire, reason = evaluate(t["kind"], price, t["trigger"], rules,
                                     thresholds)
            if not fire:
                print(f"[{band.name:<4}] {t['track']:<7} {t['ticker']:<6} "
                       f"{t['kind']:<11} {price:>8.2f} vs "
                       f"{t['trigger']:>8.2f}  {reason}")
                continue

            if t["track"] == "tradier":
                pause_flag = LOGS / ".pause_tradier"
                if pause_flag.exists():
                    reason = "?"
                    try:
                        reason = json.loads(pause_flag.read_text()).get("reason", "?")
                    except Exception:
                        pass
                    print(f"[SKIP] Tradier paused by supervisor: {reason}")
                    continue

                record = stage_tradier_order(
                    LOGS,
                    ticker=t["ticker"],
                    kind=t["kind"],
                    price=price,
                    trigger=t["trigger"],
                    thesis=t.get("thesis", ""),
                    stop_pct=t.get("stop_pct"),
                    take_pct=t.get("take_pct"),
                    suggested_action=t.get("action"),
                )
                result = auto_submit(LOGS, record["order_id"], client, governor)
                title, body = format_alert("tradier", t["kind"], t["ticker"],
                                            price, t["trigger"], record, t)
                # Tradier autonomous DOES NOT ping Telegram per user policy.
                # Trades log to decisions.jsonl + visible via /trades cmd + supervisor reads.
                if result["ok"]:
                    print(f"[EXEC] {title}  {result['message']}")
                else:
                    print(f"[BLOCK] {title}  {result['message']}")
            else:
                blocked, why = _webull_alert_blocked(alert_state, armed_key,
                                                       t["ticker"], t["kind"])
                if blocked:
                    print(f"[DEDUP] {t['ticker']} {t['kind']}: {why}")
                    continue
                record = stage_webull_suggestion(
                    LOGS,
                    ticker=t["ticker"],
                    kind=t["kind"],
                    price=price,
                    trigger=t["trigger"],
                    thesis=t.get("thesis", ""),
                    stop_pct=t.get("stop_pct"),
                    take_pct=t.get("take_pct"),
                    suggested_action=t.get("action"),
                )
                title, body = format_alert("webull", t["kind"], t["ticker"],
                                            price, t["trigger"], record, t)
                if tg:
                    tg.send_suggestion(order_id=record["order_id"],
                                        title=title, body=body)
                print(f"[SUGG] {title}")
                rec = alert_state.setdefault(armed_key, {})
                rec["armed"] = False
                rec["last_fired_ts"] = now
                rec["last_fired_date"] = _today_et()
                _save_alert_state(alert_state)

        with state_path.open("w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)


if __name__ == "__main__":
    sys.exit(main() or 0)
