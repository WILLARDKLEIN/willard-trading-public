"""Smoke test two-track architecture.

1. Stage a Webull suggestion → suggestions.jsonl
2. Stage a Tradier order → tradier_pending.jsonl
3. Run auto_submit with governor → blocks first time? Submits if passes
4. Verify decision logged
"""
import sys
from pathlib import Path

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

import yaml

from executor import (auto_submit, mark_logged, stage_tradier_order,
                       stage_webull_suggestion)
from governor import Governor
from tradier import Tradier, TradierConfig


def step(label: str) -> None:
    print(f"\n=== {label} ===")


LOGS = ROOT / "logs"

step("1. Stage Webull suggestion")
sug = stage_webull_suggestion(
    LOGS, ticker="MRVL", kind="dip_buy",
    price=154.00, trigger=155.00,
    thesis="smoke: Webull suggestion track",
)
print(f"  suggestion id={sug['order_id']}  {sug['summary']}")

step("2. Mark suggestion LOGGED (simulate user tap)")
res = mark_logged(LOGS, sug["order_id"], user_note="smoke test")
print(f"  {res['message']}")

step("3. Stage Tradier autonomous order")
trade = stage_tradier_order(
    LOGS, ticker="META", kind="dip_buy",
    price=680.00, trigger=680.00,
    thesis="smoke: Tradier autonomous track",
    stop_pct=0.08, take_pct=0.15,
)
print(f"  tradier id={trade['order_id']}  {trade['summary']}")

step("4. Governor check + autonomous submit")
cfg = TradierConfig.from_env()
client = Tradier(cfg)
gov_cfg = yaml.safe_load((ROOT / "config" / "governor.yaml").read_text())
gov = Governor(gov_cfg, LOGS / "governor_state.json")

verdict = gov.check(client, "META", trade["qty"], trade["limit_price"])
print(f"  governor pre-check: ok={verdict.ok}  reason={verdict.reason}")

if verdict.ok:
    result = auto_submit(LOGS, trade["order_id"], client, gov)
    print(f"  auto_submit: {result['message']}")
    if result["ok"]:
        oid = result["response"]["order"]["id"]
        print(f"  Tradier bracket order id={oid}")
        print(f"  (Sandbox fills bracket buy aggressively. Children OCO open.)")
        print(f"  To clean up manually: query positions, sell market, then "
               f"cancel any open OCO children individually.")
else:
    print("  (governor blocked — expected in quiet hours or post-trade cool-off)")

step("5. Check decisions.jsonl")
decisions_path = LOGS / "decisions.jsonl"
if decisions_path.exists():
    lines = decisions_path.read_text().strip().split("\n")
    print(f"  {len(lines)} decisions logged total. Last 2:")
    for line in lines[-2:]:
        import json as _json
        d = _json.loads(line)
        print(f"    {d.get('track')}/{d.get('ticker')}/{d.get('side')} "
              f"@ {d.get('limit_price') or d.get('limit_suggested')}")
print("\nSmoke test done.")
