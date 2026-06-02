"""Manual Webull trade journal CLI.

Use after placing a trade in Webull that wasn't from an agent suggestion.

Usage:
    python daemon/log_trade.py BUY 5 NVDA 220.50 --thesis "earnings beat" --stop 200 --take 240
    python daemon/log_trade.py SELL 3 AMD 445 --note "trim profit"

Writes to logs/decisions.jsonl with track=webull, executed_in=webull_manual.
Mirrors the LOGGED-button journal entry but works for any trade.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("side", choices=["BUY", "SELL", "buy", "sell"])
    p.add_argument("qty", type=int)
    p.add_argument("ticker")
    p.add_argument("price", type=float, help="Fill price (limit or average)")
    p.add_argument("--thesis", default="", help="One-sentence rationale")
    p.add_argument("--stop", type=float, default=None)
    p.add_argument("--take", type=float, default=None)
    p.add_argument("--kind", default="manual", help="dip_buy | bounce | profit_take | manual")
    p.add_argument("--note", default="")
    args = p.parse_args()

    record = {
        "ts": time.time(),
        "order_id": uuid.uuid4().hex[:8],
        "track": "webull",
        "ticker": args.ticker.upper(),
        "side": args.side.lower(),
        "qty_suggested": args.qty,
        "qty": args.qty,
        "limit_suggested": args.price,
        "limit_price": args.price,
        "stop_suggested": args.stop,
        "stop_price": args.stop,
        "take_suggested": args.take,
        "take_price": args.take,
        "thesis": args.thesis,
        "kind": args.kind,
        "executed_in": "webull_manual",
        "user_note": args.note,
    }

    decisions_path = LOGS / "decisions.jsonl"
    decisions_path.parent.mkdir(parents=True, exist_ok=True)
    with decisions_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    print(f"Logged: {record['side']} {record['qty']} {record['ticker']} "
          f"@ {record['limit_price']} (order_id={record['order_id']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
