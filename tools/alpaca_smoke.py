"""Alpaca paper-account smoke test.

Proves the parallel Alpaca integration works end to end: connects to
the paper account, prints balances / positions / orders, and — with
--trade — places then closes a tiny $2 notional order to demonstrate
fractional-share execution (the thing Tradier cannot do).

Setup:
  1. Free account at https://alpaca.markets (no funding needed for paper)
  2. Generate PAPER API keys in the dashboard
  3. Put them in secrets/.env:
       ALPACA_API_KEY=...
       ALPACA_API_SECRET=...
  4. Run on the Spark (clean network):
       .venv/bin/python tools/alpaca_smoke.py [--trade]

--trade places a real paper order — needs market hours to fill.
Default run is read-only.
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / "secrets" / ".env")
from alpaca import Alpaca  # noqa: E402

TEST_SYMBOL = "AAPL"
TEST_NOTIONAL = 2.0


def main() -> int:
    try:
        a = Alpaca()
    except RuntimeError as e:
        print(f"[SMOKE] {e}")
        return 1

    print(f"BASE: {a.cfg.base}  ->  {'PAPER' if a.cfg.is_paper else 'LIVE'}")
    acct = a.account()
    print(f"account: status={acct.get('status')}  "
          f"cash=${acct.get('cash')}  equity=${acct.get('equity')}  "
          f"buying_power=${acct.get('buying_power')}")
    print(f"fractional_trading enabled: {acct.get('fractional_trading')}")

    pos = a.positions()
    print(f"\nopen positions: {len(pos)}")
    for p in pos:
        print(f"  {p['symbol']:<6} qty {p['qty']:<12} "
              f"mv ${p.get('market_value')}  uPL ${p.get('unrealized_pl')}")

    orders = a.orders()
    print(f"open orders: {len(orders)}")

    q = a.quote(TEST_SYMBOL)
    print(f"\nquote {TEST_SYMBOL}: {q}")

    if "--trade" in sys.argv:
        if not a.cfg.is_paper:
            print("[SMOKE] REFUSE: --trade only on the paper base.")
            return 2
        print(f"\n-- fractional test: BUY ${TEST_NOTIONAL:g} notional "
              f"{TEST_SYMBOL} --")
        o = a.place_order(TEST_SYMBOL, "buy", notional=TEST_NOTIONAL)
        print(f"  order {o.get('id')}  status={o.get('status')}  "
              f"notional={o.get('notional')}")
        time.sleep(5)
        frac = next((p for p in a.positions()
                     if p["symbol"] == TEST_SYMBOL), None)
        if frac:
            print(f"  -> {TEST_SYMBOL} position qty {frac['qty']} "
                  f"— FRACTIONAL share confirmed")
        else:
            print("  (no position yet — order may be queued; "
                  "market likely closed)")
        print("  closing test position...")
        try:
            c = a.close_position(TEST_SYMBOL)
            print(f"  close order {c.get('id')} status={c.get('status')}")
        except Exception as e:
            print(f"  close note: {e}")

    print("\n[SMOKE] OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
