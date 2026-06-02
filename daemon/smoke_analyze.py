"""Smoke test the trade_json parser."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from analyze_ticker import parse_trade_json

sample = '''Some markdown
**NVDA — GO**
Headline...
<<<TRADE_JSON>>>
{
  "verdict": "GO",
  "ticker": "NVDA",
  "side": "buy",
  "qty": 5,
  "limit_price": 234.5,
  "stop_price": 220.0,
  "take_price": 250.0,
  "hold_days": 5,
  "confidence": 7,
  "strategy": "Womack",
  "reasoning": "test",
  "risk_verdict": "APPROVE"
}
<<<END>>>
trailing text'''

parsed = parse_trade_json(sample)
print(f"parsed: {parsed}")
assert parsed is not None
assert parsed["verdict"] == "GO"
print("OK")
