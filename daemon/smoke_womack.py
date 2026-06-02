"""Smoke test Womack pipeline against NVDA."""
import sys
from pathlib import Path

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from indicators import atr, last_close, sma
from news import NewsClient
from strategy_womack import (WomackParams, WomackState, evaluate,
                              compute_bracket, size_position)
from tradier import Tradier


def step(label: str) -> None:
    print(f"\n=== {label} ===")


step("1. imports + clients")
nc = NewsClient()
tc = Tradier()
print(f"  Finnhub + Tradier sandbox wired")

step("2. NVDA Finnhub recommendations")
recs = nc.recommendations("NVDA")
print(f"  {len(recs)} months of recommendations")
if recs:
    r = recs[0]
    print(f"  latest [{r.get('period')}]: buy={r.get('buy')} "
          f"strongBuy={r.get('strongBuy')} hold={r.get('hold')} "
          f"sell={r.get('sell')} strongSell={r.get('strongSell')}")

step("3. NVDA indicators")
close = last_close(tc, "NVDA")
s = sma(tc, "NVDA", 20)
a = atr(tc, "NVDA", 14)
print(f"  last close: {close}")
print(f"  20D SMA: {s:.2f}" if s else "  20D SMA: unavailable")
print(f"  14D ATR: {a:.2f}" if a else "  14D ATR: unavailable")

step("4. Bracket sizing for hypothetical $100K equity, 10% notional")
params = WomackParams()
qty = size_position(100000.0, close, a, params)
entry, stop, take = compute_bracket(close, a, params)
print(f"  qty={qty}  entry={entry}  stop={stop}  take={take}")
notional = qty * entry
print(f"  notional ${notional:.0f}  stop-loss ${(entry-stop)*qty:.0f} "
      f"({(entry-stop)/entry*100:.2f}%)  take-profit ${(take-entry)*qty:.0f} "
      f"({(take-entry)/entry*100:.2f}%)")

step("5. Evaluate full pipeline (will return None first-sight)")
state = WomackState(ROOT / "logs" / "test_womack_state.json")
held: set[str] = set()
sig = evaluate("NVDA", nc, tc, state, params, held)
print(f"  first evaluate: {sig}")

step("6. Simulate prior snapshot with fewer bullish recs + re-evaluate")
prior = state.get("NVDA")
if prior:
    prior.rec_buy = max(0, prior.rec_buy - 3)
    prior.rec_period = "2026-04-01"
    state.put("NVDA", prior)
sig = evaluate("NVDA", nc, tc, state, params, held)
print(f"  second evaluate: {sig}")

step("7. Cleanup test state")
(ROOT / "logs" / "test_womack_state.json").unlink(missing_ok=True)
print("done.")
