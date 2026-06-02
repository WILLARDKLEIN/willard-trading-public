"""Womack signal backtester — replay 1y of recommendations + price action.

Approach:
  1. Pull Finnhub recommendations history for each ticker (4 monthly buckets)
  2. Pull Tradier daily OHLC for last 365 days per ticker
  3. For each month-over-month transition, detect bullish_total delta
  4. If positive delta on month boundary, simulate entry at next month's open
     using ATR-based bracket (stop -1.5*ATR / take +2*ATR / 5-day max)
  5. Compute trade outcomes: win/loss, %return, hold days
  6. Aggregate: win rate, avg win, avg loss, expectancy, Sharpe (per-trade),
     max drawdown, fire count
  7. Write report to research/backtests/womack_<timestamp>.md

Limitations:
  - Finnhub free tier returns ~4 months of recommendation history per call,
    so we get ~3 monthly transitions per ticker per call. Universe ~497 →
    ~1500 candidate transitions across the universe.
  - Daily granularity only. Real strategy fires intra-day on monthly refresh.
  - No slippage, no commissions, sandbox-aggressive fill assumption.
  - Run once weekly or as needed — NOT during market hours (heavy API use).

Usage:
    python tools/backtest_womack.py
    python tools/backtest_womack.py --universe-limit 100  # quick run

Output: research/backtests/womack_<YYYYMMDD-HHMM>.md + console summary.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from indicators import _history  # noqa: E402
from news import NewsClient  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402


def load_universe(limit: int | None = None) -> list[str]:
    path = ROOT / "config" / "universe_sp500.txt"
    tickers = [ln.strip().upper()
                for ln in path.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.startswith("#")]
    if limit:
        tickers = tickers[:limit]
    return tickers


def bullish_total(rec: dict) -> int:
    return int(rec.get("buy", 0)) + int(rec.get("strongBuy", 0))


def find_bar(bars: list[dict], target_date: str) -> dict | None:
    """Find first bar with date >= target_date."""
    for b in bars:
        if b.get("date", "") >= target_date:
            return b
    return None


def compute_atr_at(bars: list[dict], idx: int, period: int = 14) -> float | None:
    if idx < period + 1:
        return None
    trs = []
    for i in range(idx - period, idx):
        if i <= 0:
            continue
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        prev_c = float(bars[i - 1]["close"])
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    if not trs:
        return None
    return sum(trs) / len(trs)


def compute_sma_at(bars: list[dict], idx: int, period: int = 20) -> float | None:
    if idx < period:
        return None
    closes = [float(b["close"]) for b in bars[idx - period:idx]]
    return sum(closes) / period


def simulate_trade(bars: list[dict], entry_idx: int, atr_14: float,
                    stop_mult: float = 1.5, take_mult: float = 2.0,
                    hold_max: int = 5) -> dict:
    """Simulate one trade from entry_idx. Return outcome dict."""
    if entry_idx >= len(bars):
        return {"outcome": "skip", "reason": "no entry bar"}
    entry_bar = bars[entry_idx]
    entry_price = float(entry_bar["close"])
    stop = entry_price - stop_mult * atr_14
    take = entry_price + take_mult * atr_14

    for offset in range(1, hold_max + 1):
        if entry_idx + offset >= len(bars):
            # Ran out of bars: exit at last close
            exit_price = float(bars[-1]["close"])
            ret = (exit_price - entry_price) / entry_price
            return {"outcome": "timeout-edge", "ret_pct": ret * 100,
                     "hold_days": offset, "entry": entry_price,
                     "exit": exit_price}
        bar = bars[entry_idx + offset]
        low = float(bar["low"])
        high = float(bar["high"])
        if low <= stop:
            ret = (stop - entry_price) / entry_price
            return {"outcome": "stop", "ret_pct": ret * 100,
                     "hold_days": offset, "entry": entry_price, "exit": stop}
        if high >= take:
            ret = (take - entry_price) / entry_price
            return {"outcome": "take", "ret_pct": ret * 100,
                     "hold_days": offset, "entry": entry_price, "exit": take}

    exit_price = float(bars[entry_idx + hold_max]["close"])
    ret = (exit_price - entry_price) / entry_price
    return {"outcome": "timeout", "ret_pct": ret * 100,
             "hold_days": hold_max, "entry": entry_price, "exit": exit_price}


def evaluate_ticker(ticker: str, news_client: NewsClient,
                     tradier_client: Tradier,
                     stop_mult: float, take_mult: float,
                     hold_max: int) -> list[dict]:
    """Return list of trade outcomes for a ticker over available history."""
    trades: list[dict] = []
    try:
        recs = news_client.recommendations(ticker)
    except Exception:
        return trades
    if not recs or len(recs) < 2:
        return trades

    bars = _history(tradier_client, ticker, days=365)
    if not bars or len(bars) < 30:
        return trades

    # Finnhub returns most recent first. We want oldest first to walk forward.
    recs_chrono = list(reversed(recs))

    for i in range(1, len(recs_chrono)):
        prior = recs_chrono[i - 1]
        current = recs_chrono[i]
        rec_delta = bullish_total(current) - bullish_total(prior)
        if rec_delta < 1:
            continue

        period = current.get("period", "")
        if not period:
            continue

        # Find bar at start of `period` (entry month). Approximate: first bar
        # on or after period date.
        entry_bar = find_bar(bars, period)
        if entry_bar is None:
            continue
        entry_idx = bars.index(entry_bar)

        atr_14 = compute_atr_at(bars, entry_idx, 14)
        sma_20 = compute_sma_at(bars, entry_idx, 20)
        if atr_14 is None or sma_20 is None:
            continue
        entry_close = float(entry_bar["close"])
        if entry_close < sma_20:
            continue  # uptrend filter

        outcome = simulate_trade(bars, entry_idx, atr_14, stop_mult,
                                   take_mult, hold_max)
        if outcome.get("outcome") == "skip":
            continue
        outcome["ticker"] = ticker
        outcome["period"] = period
        outcome["rec_delta"] = rec_delta
        outcome["atr_14"] = atr_14
        trades.append(outcome)

    return trades


def aggregate(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0}
    rets = [t["ret_pct"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    summary = {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": (len(wins) / len(trades)) * 100,
        "avg_ret_pct": statistics.mean(rets),
        "median_ret_pct": statistics.median(rets),
        "avg_win_pct": statistics.mean(wins) if wins else 0,
        "avg_loss_pct": statistics.mean(losses) if losses else 0,
        "best_pct": max(rets),
        "worst_pct": min(rets),
        "expectancy_pct": (
            ((len(wins) / len(trades)) * (statistics.mean(wins) if wins else 0))
            + ((len(losses) / len(trades)) * (statistics.mean(losses) if losses else 0))
        ),
    }
    if len(rets) > 1:
        summary["stdev_pct"] = statistics.stdev(rets)
        if summary["stdev_pct"] > 0:
            summary["sharpe_per_trade"] = (
                summary["avg_ret_pct"] / summary["stdev_pct"])

    outcomes: dict[str, int] = {}
    for t in trades:
        outcomes[t["outcome"]] = outcomes.get(t["outcome"], 0) + 1
    summary["outcomes"] = outcomes

    return summary


def write_report(trades: list[dict], summary: dict, out_path: Path,
                  params: dict) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# Womack backtest — {datetime.now().isoformat()}", "",
              "## Params", "```yaml"]
    for k, v in params.items():
        lines.append(f"{k}: {v}")
    lines.append("```")
    lines.append("\n## Summary\n")
    lines.append("```")
    for k, v in summary.items():
        if isinstance(v, float):
            lines.append(f"{k}: {v:.3f}")
        else:
            lines.append(f"{k}: {v}")
    lines.append("```")
    lines.append("\n## Top 20 winners\n")
    winners = sorted(trades, key=lambda t: t["ret_pct"], reverse=True)[:20]
    for t in winners:
        lines.append(f"- {t['ticker']} {t['period']} +{t['ret_pct']:.2f}% "
                      f"({t['outcome']}, {t['hold_days']}d, "
                      f"delta {t['rec_delta']})")
    lines.append("\n## Top 20 losers\n")
    losers = sorted(trades, key=lambda t: t["ret_pct"])[:20]
    for t in losers:
        lines.append(f"- {t['ticker']} {t['period']} {t['ret_pct']:.2f}% "
                      f"({t['outcome']}, {t['hold_days']}d, "
                      f"delta {t['rec_delta']})")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--universe-limit", type=int, default=None,
                    help="Cap universe size for quick runs")
    p.add_argument("--stop-mult", type=float, default=1.5)
    p.add_argument("--take-mult", type=float, default=2.0)
    p.add_argument("--hold-max", type=int, default=5)
    p.add_argument("--inter-call-sleep", type=float, default=1.1)
    args = p.parse_args()

    nc = NewsClient()
    tc = Tradier()
    universe = load_universe(args.universe_limit)
    print(f"backtesting Womack across {len(universe)} tickers...")

    all_trades: list[dict] = []
    errors = 0
    for i, ticker in enumerate(universe):
        try:
            trades = evaluate_ticker(ticker, nc, tc, args.stop_mult,
                                       args.take_mult, args.hold_max)
            all_trades.extend(trades)
        except Exception as e:
            print(f"  {ticker} err: {e}", file=sys.stderr)
            errors += 1
        if (i + 1) % 25 == 0:
            print(f"  {i+1}/{len(universe)}: cumulative trades={len(all_trades)} errors={errors}")
        time.sleep(args.inter_call_sleep)

    summary = aggregate(all_trades)
    summary["errors"] = errors
    summary["universe_size"] = len(universe)
    print("\n=== SUMMARY ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out_path = ROOT / "research" / "backtests" / f"womack_{stamp}.md"
    params = vars(args)
    write_report(all_trades, summary, out_path, params)
    print(f"\nReport: {out_path}")

    # Append entry to research INDEX.md backtests table
    index_path = ROOT / "research" / "INDEX.md"
    if index_path.exists():
        idx = index_path.read_text(encoding="utf-8")
        entry = (f"| {stamp} | Womack | last-year recs | "
                  f"win={summary.get('win_rate_pct', 0):.1f}% "
                  f"exp={summary.get('expectancy_pct', 0):.2f}% "
                  f"n={summary['trades']} | "
                  f"[{out_path.name}](backtests/{out_path.name}) |")
        if "(none yet)" in idx:
            idx = idx.replace(
                "| - | - | - | - | (none yet) |",
                entry)
        else:
            marker = "## Backtests (research/backtests/)"
            if marker in idx:
                idx = idx.replace(
                    "| When | Strategy | Window | Result | Doc |\n|------|----------|--------|--------|-----|",
                    "| When | Strategy | Window | Result | Doc |\n|------|----------|--------|--------|-----|\n" + entry)
        index_path.write_text(idx, encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
