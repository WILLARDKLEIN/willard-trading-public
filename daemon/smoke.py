"""Smoke test — verifies Tradier client, yfinance, and executor wiring.

Run: .venv\Scripts\python.exe daemon\smoke.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))

load_dotenv(ROOT / "secrets" / ".env")

from executor import stage_pending_order, load_pending  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402


def step(label: str) -> None:
    print(f"\n=== {label} ===")


step("1. Tradier env load")
cfg = TradierConfig.from_env()
print(f"  base: {cfg.base}")
print(f"  acct: {cfg.account_id}")
print(f"  sandbox: {cfg.is_sandbox}")

step("2. Tradier quote (NVDA)")
client = Tradier(cfg)
nvda = client.quote("NVDA")
print(f"  NVDA last: {nvda}")

step("3. Tradier balances")
b = client.balances()
total = b["balances"]["total_cash"]
buying = b["balances"]["margin"]["stock_buying_power"]
print(f"  total_cash: ${total:,.2f}")
print(f"  stock_buying_power: ${buying:,.2f}")

step("4. Tradier batch quotes (NVDA, AMD, MRVL, QCOM)")
batch = client.quotes(["NVDA", "AMD", "MRVL", "QCOM"])
quotes = batch.get("quotes", {}).get("quote", [])
if isinstance(quotes, dict):
    quotes = [quotes]
for q in quotes:
    print(f"  {q['symbol']:<6} last {q.get('last'):>8}  bid/ask {q.get('bid')}/{q.get('ask')}")

step("5. Stage a pending order (dip_buy MRVL)")
record = stage_pending_order(
    ROOT / "logs",
    ticker="MRVL",
    kind="dip_buy",
    price=154.00,
    trigger=155.00,
    thesis="smoke test — not a real signal",
)
print(f"  staged order_id: {record['order_id']}")
print(f"  summary: {record['summary']}")

step("6. Read pending log")
pending = load_pending(ROOT / "logs")
print(f"  pending count: {len(pending)}")
for r in pending:
    print(f"    [{r['order_id']}] {r['summary']}  status={r['status']}")

step("7. Preview order via Tradier sandbox")
prev = client.preview_order(
    symbol=record["ticker"],
    side=record["side"],
    qty=record["qty"],
    order_type="limit",
    price=record["limit_price"],
)
print(f"  preview status: {prev['order'].get('status')}")
print(f"  cost: ${prev['order'].get('order_cost')}")
print(f"  margin_change: ${prev['order'].get('margin_change')}")

print("\nAll steps passed.")
