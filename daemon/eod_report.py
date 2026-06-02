"""EOD report — fires Telegram summary daily at 16:30 ET (or on demand).

Sections:
  1. Day P&L estimate from decisions.jsonl (paper-money Tradier)
  2. Trades fired today by track + strategy
  3. Open Tradier positions
  4. Supervisor's notable notes from today
  5. News catalysts that mattered
  6. Tomorrow's earnings calendar (held tickers)
  7. Anything Willard should review

Run modes:
    python daemon/eod_report.py            # daemon mode, waits til 16:30 ET
    python daemon/eod_report.py --now      # one-shot, fires immediately
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import date, datetime, time as dtime, timedelta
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

from news import NewsClient  # noqa: E402
from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

LOGS = ROOT / "logs"
ET = ZoneInfo("America/New_York")
REPORT_TIME_ET = dtime(16, 30)


def today_unix_start_et() -> float:
    now_et = datetime.now(ET)
    start = datetime.combine(now_et.date(), dtime(0, 0), tzinfo=ET)
    return start.timestamp()


def load_today_decisions() -> list[dict]:
    p = LOGS / "decisions.jsonl"
    if not p.exists():
        return []
    cutoff = today_unix_start_et()
    out = []
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("ts", 0) >= cutoff:
            out.append(r)
    return out


def load_today_supervisor() -> list[dict]:
    p = LOGS / "supervisor.jsonl"
    if not p.exists():
        return []
    cutoff = today_unix_start_et()
    out = []
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("ts", 0) >= cutoff:
            out.append(r)
    return out


def load_today_news(min_score: int = 6) -> list[dict]:
    p = LOGS / "news_feed.jsonl"
    if not p.exists():
        return []
    cutoff = today_unix_start_et()
    out = []
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("ts", 0) >= cutoff and r.get("score", 0) >= min_score:
            out.append(r)
    return out


def fetch_positions_pnl(client: Tradier) -> tuple[list[dict], float]:
    try:
        data = client.positions()
    except Exception:
        return [], 0.0
    pos = data.get("positions")
    if not pos or pos == "null":
        return [], 0.0
    items = pos.get("position", [])
    if isinstance(items, dict):
        items = [items]
    enriched = []
    total_pnl = 0.0
    for p in items:
        ticker = p.get("symbol", "")
        qty = float(p.get("quantity", 0))
        cost_basis = float(p.get("cost_basis", 0))
        try:
            last = client.quote(ticker)
        except Exception:
            last = None
        if last is None or qty <= 0:
            enriched.append({"ticker": ticker, "qty": qty,
                              "cost": cost_basis, "last": None, "pnl": 0})
            continue
        market_value = last * qty
        pnl = market_value - cost_basis
        total_pnl += pnl
        enriched.append({"ticker": ticker, "qty": qty,
                          "cost": cost_basis, "last": last,
                          "market_value": market_value, "pnl": pnl})
    return enriched, total_pnl


def fetch_tomorrow_earnings(news_client: NewsClient,
                              tickers: set[str]) -> list[dict]:
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    try:
        events = news_client.earnings_calendar(tomorrow, tomorrow)
    except Exception:
        return []
    return [e for e in events if (e.get("symbol") or "").upper() in tickers]


def build_report() -> str:
    decisions = load_today_decisions()
    supervisor = load_today_supervisor()
    news = load_today_news()

    try:
        cfg = TradierConfig.from_env()
        tc = Tradier(cfg)
    except Exception:
        tc = None
    try:
        nc = NewsClient()
    except Exception:
        nc = None

    positions, total_pnl = fetch_positions_pnl(tc) if tc else ([], 0.0)

    lines = [f"📊 EOD REPORT — {datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')}",
              ""]

    # Section 1: P&L
    lines.append("=== Open Tradier P&L ===")
    if positions:
        for p in positions:
            if p.get("last") is None:
                lines.append(f"  {p['ticker']} x{p['qty']:.0f} cost ${p['cost']:.2f}  (no quote)")
            else:
                pnl = p["pnl"]
                sign = "+" if pnl >= 0 else ""
                lines.append(f"  {p['ticker']} x{p['qty']:.0f} "
                              f"@ ${p['last']:.2f}  P&L {sign}${pnl:.2f}")
        lines.append(f"  TOTAL: {'+' if total_pnl >= 0 else ''}${total_pnl:.2f}")
    else:
        lines.append("  No open positions.")

    # Section 2: Trades today
    lines.append("\n=== Trades today ===")
    if decisions:
        counts = Counter(d.get("track", "?") for d in decisions)
        lines.append(f"  {len(decisions)} decisions: {dict(counts)}")
        for d in decisions:
            when = datetime.fromtimestamp(d["ts"], ET).strftime("%H:%M")
            track = d.get("track", "?")
            side = d.get("side", "?")
            qty = d.get("qty") or d.get("qty_suggested") or "?"
            ticker = d.get("ticker", "?")
            price = d.get("limit_price") or d.get("limit_suggested") or "?"
            kind = d.get("kind", "")
            lines.append(f"  [{when}] {track} {side} {qty} {ticker} @ {price} ({kind})")
    else:
        lines.append("  No trades today.")

    # Section 3: Supervisor notes
    lines.append("\n=== Supervisor cycles ===")
    if supervisor:
        for s in supervisor:
            when = datetime.fromtimestamp(s["ts"], ET).strftime("%H:%M")
            summary = (s.get("parsed") or {}).get("summary", "?")
            lines.append(f"  [{when}] {summary[:200]}")
    else:
        lines.append("  No supervisor cycles logged today.")

    # Section 4: Notable news
    lines.append("\n=== Top news (score >=6) ===")
    if news:
        top = sorted(news, key=lambda n: n.get("score", 0), reverse=True)[:10]
        for n in top:
            lines.append(f"  [{n['ticker']}/{n.get('category')}/s{n.get('score')}] "
                          f"{n['headline'][:120]}")
    else:
        lines.append("  No material catalysts today.")

    # Section 5: Tomorrow's earnings (held + watchlist)
    lines.append("\n=== Tomorrow's earnings (held only) ===")
    if nc and positions:
        held_tickers = {p["ticker"] for p in positions}
        earnings = fetch_tomorrow_earnings(nc, held_tickers)
        if earnings:
            for e in earnings:
                lines.append(f"  {e.get('symbol')} Q{e.get('quarter')} "
                              f"{e.get('year')} (est EPS {e.get('epsEstimate')})")
        else:
            lines.append("  None.")
    else:
        lines.append("  (skipped)")

    lines.append("\n— End of report —")
    return "\n".join(lines)


def fire_report() -> None:
    report = build_report()
    print(report)
    try:
        tg = TelegramBot()
        tg.send_text(report, markdown=False)
    except Exception as e:
        print(f"[EOD ERR] Telegram send failed: {e}", file=sys.stderr)


def daemon_loop() -> None:
    print(f"[BOOT] EOD report daemon. Fires daily at {REPORT_TIME_ET} ET.")
    fired_today: date | None = None
    while True:
        now_et = datetime.now(ET)
        if (now_et.weekday() < 5
                and now_et.time() >= REPORT_TIME_ET
                and fired_today != now_et.date()):
            try:
                fire_report()
            except Exception as e:
                print(f"[EOD CYCLE ERR] {e}", file=sys.stderr)
            fired_today = now_et.date()
        time.sleep(60)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--now", action="store_true", help="Fire immediately")
    args = p.parse_args()
    if args.now:
        fire_report()
    else:
        daemon_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
