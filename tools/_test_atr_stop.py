"""Smoke-test atr_stop_pct against current Alpaca holdings + a few movers.
Validates the bars() data call, TR math, and STOP_PCT floor / STOP_PCT_MAX cap.
Read-only — places no orders."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))

from _boot import configure_io
configure_io()
import truststore
truststore.inject_into_ssl()
from dotenv import load_dotenv
load_dotenv(ROOT / "secrets" / ".env")

from alpaca import Alpaca  # noqa: E402
import alpaca_hunter as h  # noqa: E402

alp = Alpaca()
syms = [p["symbol"].upper() for p in alp.positions()]
syms += ["NVDA", "QBTS", "RGTI"]  # add known high-vol movers for contrast

print(f"floor={h.STOP_PCT:.0%} mult={h.STOP_ATR_MULT} cap={h.STOP_PCT_MAX:.0%}")
print(f"{'SYM':<6} {'price':>8} {'nbars':>6} {'stop%':>7}")
for s in dict.fromkeys(syms):
    price = alp.quote(s) or 0.0
    nbars = len(alp.bars(s, timeframe="1Day", limit=15))
    stop = h.atr_stop_pct(alp, s, price)
    print(f"{s:<6} {price:>8.2f} {nbars:>6} {stop*100:>6.1f}%")
