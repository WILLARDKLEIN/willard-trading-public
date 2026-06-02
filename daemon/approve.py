"""Approval CLI — review pending orders, confirm, submit to Tradier.

Usage:
    python daemon/approve.py              # list all pending
    python daemon/approve.py <order_id>   # show + interactive approve
    python daemon/approve.py <order_id> --yes   # non-interactive submit
    python daemon/approve.py <order_id> --reject

Submits to whichever Tradier env TRADIER_BASE points to. Default sandbox.
Always shows preview first; you confirm twice for production.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

from executor import (load_pending, reject_pending, submit_pending,
                        update_pending_status)
from tradier import Tradier, TradierConfig

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
SECRETS = ROOT / "secrets" / ".env"


def fmt_pending(r: dict) -> str:
    age_s = int(time.time() - r["ts"])
    return (
        f"  [{r['order_id']}] {r['summary']}\n"
        f"          thesis: {r['thesis']}\n"
        f"          trigger {r['trigger_price']:.2f}  observed {r['observed_price']:.2f}  "
        f"age {age_s}s"
    )


def list_pending() -> int:
    pending = load_pending(LOGS)
    if not pending:
        print("No pending orders.")
        return 0
    print(f"Pending orders ({len(pending)}):")
    for r in pending:
        print(fmt_pending(r))
    print("\nApprove: python daemon/approve.py <order_id>")
    return 0


def submit(order_id: str, *, interactive: bool, reject: bool) -> int:
    if reject:
        result = reject_pending(LOGS, order_id)
        print(result["message"])
        return 0 if result["ok"] else 1

    pending = load_pending(LOGS)
    match = next((r for r in pending if r["order_id"] == order_id), None)
    if not match:
        print(f"Order {order_id} not found in pending.")
        return 1

    print(fmt_pending(match))
    print()

    try:
        cfg = TradierConfig.from_env()
    except RuntimeError as e:
        print(f"Tradier not configured: {e}")
        return 2

    env_label = "SANDBOX" if cfg.is_sandbox else "PRODUCTION"
    print(f"Target env: {env_label}  ({cfg.base})")

    client = Tradier(cfg)

    preview = client.preview_order(
        symbol=match["ticker"],
        side=match["side"],
        qty=match["qty"],
        order_type="limit",
        price=match["limit_price"],
    )
    print("Preview response:")
    print(json.dumps(preview, indent=2))

    if interactive:
        prompt = f"Submit to {env_label}? type YES to confirm: "
        ans = input(prompt).strip()
        if ans != "YES":
            print("Aborted (no submit).")
            return 0
        if not cfg.is_sandbox:
            ans2 = input("PRODUCTION — type ticker to double-confirm: ").strip().upper()
            if ans2 != match["ticker"]:
                print("Double-confirm failed. Aborted.")
                return 0

    result = submit_pending(LOGS, order_id, client)
    print(result["message"])
    if result["ok"]:
        print("Submit response:")
        print(json.dumps(result["response"], indent=2))
        print(f"Logged to {LOGS / 'decisions.jsonl'}")
        return 0
    return 3


def main() -> int:
    load_dotenv(SECRETS)
    p = argparse.ArgumentParser()
    p.add_argument("order_id", nargs="?")
    p.add_argument("--yes", action="store_true", help="non-interactive submit")
    p.add_argument("--reject", action="store_true")
    args = p.parse_args()

    if not args.order_id:
        return list_pending()
    return submit(args.order_id, interactive=not args.yes, reject=args.reject)


if __name__ == "__main__":
    sys.exit(main())
