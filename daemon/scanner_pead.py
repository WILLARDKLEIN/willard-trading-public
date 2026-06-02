"""PEAD (Post-Earnings Announcement Drift) scanner daemon.

Reads Finnhub earnings calendar daily. For each reporting company, checks:
  - did EPS actual beat estimate by >= min_beat_pct?
  - did open-day price gap up by >= min_gap_pct vs prior close?

If both, fires OTOCO via existing executor + governor. Cold-start silent.

Cycle: once at 09:55 ET (5min after open settle), then every 60min during
hours to catch later reports. Tracks seen earnings events in
`logs/.pead_seen.json`.

Run: .venv\\Scripts\\python.exe daemon\\scanner_pead.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime, timedelta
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
from news import NewsClient  # noqa: E402
from strategy_womack import compute_bracket, size_position  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
SEEN_PATH = LOGS / ".pead_seen.json"

ET = ZoneInfo("America/New_York")
POLL_MINUTES = 60


def load_params() -> dict:
    return yaml.safe_load((CONFIG / "strategy_pead.yaml").read_text())


def load_universe() -> set[str]:
    # Russell 3000 — PEAD only filters earnings-calendar hits against this
    # set, so a wide universe adds near-zero API cost (no per-ticker loop).
    path = CONFIG / "universe_russell3000.txt"
    return {ln.strip().upper()
             for ln in path.read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.startswith("#")}


def in_market_hours() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    from datetime import time as dtime
    return dtime(9, 55) <= now_et.time() <= dtime(16, 0)


def load_seen() -> set[str]:
    if SEEN_PATH.exists():
        try:
            return set(json.loads(SEEN_PATH.read_text()))
        except Exception:
            pass
    return set()


def save_seen(ids: set[str]) -> None:
    if len(ids) > 5000:
        ids = set(list(ids)[-5000:])
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEEN_PATH.write_text(json.dumps(sorted(ids)))


def fetch_recent_calendar(news_client: NewsClient,
                            lookahead_days: int = 2) -> list[dict]:
    today = date.today()
    start = today - timedelta(days=lookahead_days)
    end = today
    return news_client.earnings_calendar(start.isoformat(), end.isoformat())


def event_key(ev: dict) -> str:
    return f"{ev.get('symbol')}|{ev.get('date')}|{ev.get('quarter')}|{ev.get('year')}"


def beat_score(ev: dict) -> float | None:
    est = ev.get("epsEstimate")
    act = ev.get("epsActual")
    if est is None or act is None:
        return None
    try:
        est = float(est)
        act = float(act)
    except Exception:
        return None
    if abs(est) < 0.01:
        return None
    return (act - est) / abs(est)


def compute_open_gap(client: Tradier, ticker: str) -> float | None:
    """Today's open vs prior close, as a fraction. Returns None if missing."""
    try:
        data = client.quotes([ticker])
        q = data.get("quotes", {}).get("quote")
        if isinstance(q, list):
            q = q[0] if q else None
        if not q:
            return None
        op = q.get("open")
        prev = q.get("prevclose")
        if op is None or prev is None:
            return None
        op = float(op)
        prev = float(prev)
        if prev <= 0:
            return None
        return (op - prev) / prev
    except Exception:
        return None


def get_vix(client: Tradier) -> float | None:
    """Current VIX level. None if the quote is unavailable."""
    try:
        return client.quote("VIX")
    except Exception:
        return None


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


def fire_signal(ev: dict, beat_pct: float, gap_pct: float,
                  tradier_client: Tradier, governor: Governor,
                  params: dict) -> dict:
    bal = tradier_client.balances()["balances"]
    equity = float(bal.get("total_equity", 0))
    if equity <= 0:
        return {"ok": False, "message": "zero equity"}

    ticker = ev["symbol"].upper()
    price = last_close(tradier_client, ticker)
    atr_14 = atr(tradier_client, ticker, period=14)
    if price is None or atr_14 is None or atr_14 <= 0:
        return {"ok": False, "message": "indicator unavail"}

    from strategy_womack import WomackParams
    wparams = WomackParams(
        stop_atr_mult=params["stop_atr_mult"],
        take_atr_mult=params["take_atr_mult"],
        target_position_pct=params["target_position_pct"],
        min_price=params["min_price"],
        max_price=params["max_price"],
    )
    qty = size_position(equity, price, atr_14, wparams)
    entry, stop, take = compute_bracket(price, atr_14, wparams)

    thesis = (f"PEAD: EPS beat {beat_pct*100:.1f}% "
                f"(actual {ev.get('epsActual')} vs est {ev.get('epsEstimate')}), "
                f"day-1 gap {gap_pct*100:.1f}%, "
                f"Q{ev.get('quarter')} {ev.get('year')}")

    record = stage_tradier_order(
        LOGS,
        ticker=ticker,
        kind="dip_buy",
        price=price,
        trigger=price,
        thesis=thesis,
        stop_pct=params["stop_atr_mult"] * atr_14 / max(price, 0.01),
        take_pct=params["take_atr_mult"] * atr_14 / max(price, 0.01),
    )
    record["qty"] = qty
    record["limit_price"] = entry
    record["stop_price"] = stop
    record["take_price"] = take
    record["summary"] = (f"BUY {qty} {ticker} @ limit {entry:.2f} "
                          f"(stop {stop:.2f} / take {take:.2f}) [PEAD]")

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


def evaluate(ev: dict, tradier_client: Tradier, universe: set[str],
              held: set[str], params: dict) -> tuple[bool, str, float, float]:
    """Return (fire, reason, beat_pct, gap_pct)."""
    ticker = (ev.get("symbol") or "").upper()
    if not ticker or ticker not in universe:
        return False, "not in universe", 0, 0
    if ticker in held:
        return False, "already held", 0, 0

    bp = beat_score(ev)
    if bp is None:
        return False, "no actual/est", 0, 0
    if bp < params["min_beat_pct"]:
        return False, f"beat {bp*100:.1f}% below cutoff", bp, 0

    # Gap check: today's OPEN vs prior CLOSE (per pead.md spec). Tradier
    # /markets/quotes returns both `open` and `prevclose` on the live quote.
    gap_pct = compute_open_gap(tradier_client, ticker)
    if gap_pct is None:
        return False, "no gap data (open/prevclose unavail)", bp, 0
    if gap_pct < params["min_gap_pct"]:
        return False, f"gap {gap_pct*100:.1f}% below cutoff", bp, gap_pct

    price = last_close(tradier_client, ticker)
    if price is None:
        return False, "no price", bp, gap_pct

    sma_20 = sma(tradier_client, ticker, 20)
    if sma_20 is None or (params["require_above_20d_sma"] and price < sma_20):
        return False, "below 20D SMA", bp, gap_pct

    if price < params["min_price"] or price > params["max_price"]:
        return False, "price out of range", bp, gap_pct

    return True, "fire", bp, gap_pct


def main() -> int:
    try:
        nc = NewsClient()
        cfg = TradierConfig.from_env()
        tc = Tradier(cfg)
    except RuntimeError as e:
        print(f"[BOOT FATAL] {e}")
        return 1
    if not cfg.is_sandbox:
        print("[BOOT REFUSE] PEAD only in sandbox.")
        return 2

    governor_cfg = yaml.safe_load((CONFIG / "governor.yaml").read_text())
    governor = Governor(governor_cfg, LOGS / "governor_state.json")
    params = load_params()
    universe = load_universe()
    seen = load_seen()
    cold = params.get("cold_start_silent", True) and len(seen) == 0
    print(f"[BOOT] PEAD scanner. universe={len(universe)} seen={len(seen)} cold={cold}")

    while True:
        if not in_market_hours():
            time.sleep(300)
            continue

        # Regime gate: PEAD's edge is validated only at VIX>=20 (in calm
        # markets the rule's expectancy collapses ~+1.9%/trade -> ~0).
        # When gated the cycle still EVALUATES and logs every candidate —
        # the training corpus keeps growing in calm regimes — but the
        # actual fire is suppressed. Fail-open on a missing quote.
        vix = get_vix(tc)
        min_vix = params.get("min_vix", 0)
        gated = vix is not None and vix < min_vix
        if gated:
            print(f"[PEAD GATE] VIX {vix:.1f} < {min_vix:g} — calm regime; "
                   f"evaluating for data, firing suppressed.")
        elif vix is None:
            print("[PEAD GATE] VIX unavailable — proceeding (fail-open).",
                   file=sys.stderr)

        try:
            events = fetch_recent_calendar(nc, params["calendar_lookahead_days"])
        except Exception as e:
            print(f"[PEAD CAL ERR] {e}", file=sys.stderr)
            time.sleep(60)
            continue

        held = get_held(tc)
        fires = 0
        considered = 0
        skips: dict[str, int] = {}

        for ev in events:
            k = event_key(ev)
            if k in seen:
                continue
            considered += 1
            # Cold-start silent: only suppress events ≥2 days old. Today's
            # and yesterday's events stay evaluable so a real-time fire still
            # works on launch day. (Bug fix 2026-05-14: previously seeded all
            # events into `seen` and skipped, killing CSCO PEAD entry.)
            if cold:
                ev_date_str = (ev.get("date") or "")[:10]
                try:
                    ev_date = date.fromisoformat(ev_date_str)
                    hold_days = params.get("hold_days_max", 5)
                    cutoff = date.today() - timedelta(days=hold_days)
                    if ev_date < cutoff:
                        seen.add(k)
                        continue
                except Exception:
                    # Unparseable date: be conservative, seed and skip
                    seen.add(k)
                    continue
                # Recent event during cold start — fall through to evaluate
            seen.add(k)

            fire, reason, beat_pct, gap_pct = evaluate(ev, tc, universe,
                                                        held, params)
            if not fire:
                cat = decision_log.bucket(reason)
                skips[cat] = skips.get(cat, 0) + 1
                # Log genuine candidates (had EPS data) as training records.
                # Pre-EPS early exits aren't decision points worth keeping.
                if reason not in ("not in universe", "already held",
                                   "no actual/est"):
                    decision_log.record_candidate(
                        "pead", ev.get("symbol", ""), "skipped", reason,
                        {"beat_pct": round(beat_pct, 4),
                         "gap_pct": round(gap_pct, 4)})
                if beat_pct > 0:
                    print(f"[PEAD SKIP] {ev.get('symbol')} {reason} "
                           f"(beat={beat_pct*100:.1f}%)")
                continue
            if gated:
                print(f"[PEAD GATE] {ev.get('symbol')} meets rule "
                       f"(beat={beat_pct*100:.1f}% gap={gap_pct*100:.1f}%) "
                       f"— VIX {vix:.1f}<{min_vix:g}, firing suppressed")
                decision_log.record_candidate(
                    "pead", ev.get("symbol", ""), "skipped", "vix_gated",
                    {"beat_pct": round(beat_pct, 4),
                     "gap_pct": round(gap_pct, 4), "vix": round(vix, 1)})
                continue
            decision_log.record("pead", "signal",
                                ticker=ev.get("symbol", ""), side="buy",
                                beat=round(beat_pct, 4),
                                gap=round(gap_pct, 4))
            print(f"[PEAD FIRE] {ev.get('symbol')} beat={beat_pct*100:.1f}% "
                   f"gap={gap_pct*100:.1f}%")
            result = fire_signal(ev, beat_pct, gap_pct, tc, governor, params)
            fires += 1
            print(f"[PEAD RESULT] {result.get('message')}")

        cold = False
        save_seen(seen)
        print(f"[PEAD CYCLE] considered={considered} fires={fires} "
               f"seen={len(seen)} sleep {POLL_MINUTES}m")
        decision_log.record("pead", "cycle", considered=considered,
                            fires=fires, skips=skips, vix=vix, gated=gated)
        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
