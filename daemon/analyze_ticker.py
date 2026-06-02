"""TradingAgents-style multi-role analysis pipeline for a single ticker.

5 sequential claude CLI passes (Sonnet):
    analyst -> researcher -> trader -> risk -> synthesizer

Each role gets a focused system prompt + accumulated context from prior roles.
Final synthesizer output is structured for Telegram delivery.

Inspired by TauricResearch/TradingAgents (LangGraph multi-agent debate) but
implemented via subprocess to use existing Claude Code auth — no extra API
key, no extra deps.

Usage:
    python daemon/analyze_ticker.py NVDA
    python daemon/analyze_ticker.py MRVL --telegram
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import truststore
truststore.inject_into_ssl()

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

import re

from claude_cli import claude_bin  # noqa: E402
from executor import auto_submit, stage_tradier_order  # noqa: E402
from governor import Governor  # noqa: E402
from indicators import atr, last_close, sma  # noqa: E402
from news import NewsClient  # noqa: E402
from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

TRADE_JSON_RE = re.compile(r"<<<TRADE_JSON>>>\s*(\{.*?\})\s*<<<END>>>", re.DOTALL)

LOGS = ROOT / "logs"
ANALYZE_LOG = LOGS / "analyses.jsonl"

ET = ZoneInfo("America/New_York")


ROLE_PROMPTS = {
    "analyst": """You are the fundamentals + technicals analyst for a multi-role trading analysis. Compile facts only, no recommendation yet.

Output ~300 words structured markdown covering:
- Current price + position vs 20D/50D SMA
- ATR(14) + recent volatility regime
- Recent earnings: actual vs estimate, beat %
- Recent material news (last 7 days, score >= 6)
- Open analyst recommendations bullish/bearish split
- Sector + held by Willard? Position size if so

No final verdict. Just facts.""",

    "researcher": """You are the contextual researcher. Given the analyst's facts (in user message), provide:
- What's the macro setup right now (rates, vol, sector rotation if known)
- Pending catalysts next 5 trading days (earnings, FOMC, key data)
- The strongest bull thesis someone smart could make
- The strongest bear thesis
- Any historical pattern this setup matches

Output ~300 words. Both sides argued in good faith. No final answer.""",

    "trader": """You are the trader. Given analyst facts + researcher context (in user message), propose a concrete trade plan.

Output ~250 words covering:
- ENTRY: limit price + qty assuming 10% of $100K paper budget
- STOP: dollar level + reason
- TAKE: dollar level + reason
- Holding period
- Confidence 1-10
- Strategy alignment (Womack / PEAD / news-event / chart / discretionary)

Concrete numbers. No hedging filler.""",

    "risk": """You are the risk manager. Stress-test the trader's proposal (in user message).

Output ~250 words covering:
- Worst-case 1-day move (-2 ATR, gap-down on news scenario)
- Position correlation with Willard's existing semis-heavy book
- Liquidity: position vs avg daily volume
- Stop-skip risk (overnight gaps)
- Earnings overlap risk (does holding period cross earnings?)
- Governor caps check
- Final verdict: APPROVE / TIGHTEN / REJECT with reason

Specific objections, no hand-wavy.""",

    "synthesizer": """You are the synthesizer. Read all four prior roles' outputs (in user message) and produce a Telegram-friendly verdict AND a structured JSON block.

First section: markdown brief, under 1200 chars total, this structure:

**[TICKER] — GO / WAIT / SKIP**
Headline (one line, what this is)

Confidence: X/10
Strategy: <alignment>

If GO:
  Order: BUY/SELL N TICKER @ limit X.XX
  Stop: X.XX  Take: X.XX
  Hold: N days

Top reasons FOR:
  - ...
  - ...
  - ...

Top reasons AGAINST:
  - ...
  - ...
  - ...

Question for Willard: <one sentence>

Second section: STRUCTURED JSON between markers below. The auto-execute path parses this. If verdict != GO, leave order fields null. Always emit the block even on WAIT/SKIP.

<<<TRADE_JSON>>>
{
  "verdict": "GO" | "WAIT" | "SKIP",
  "ticker": "TICKER",
  "side": "buy" | "sell" | null,
  "qty": <int> | null,
  "limit_price": <float> | null,
  "stop_price": <float> | null,
  "take_price": <float> | null,
  "hold_days": <int> | null,
  "confidence": <int 1-10>,
  "strategy": "Womack" | "PEAD" | "news-event" | "chart" | "discretionary" | null,
  "reasoning": "1-line summary",
  "risk_verdict": "APPROVE" | "TIGHTEN" | "REJECT"
}
<<<END>>>""",
}


def invoke_role(role: str, user_msg: str, model: str = "sonnet") -> str:
    system = ROLE_PROMPTS[role]
    # user_msg via STDIN — large context as argv hits the Windows
    # ~32KB command-line limit (WinError 206 / FileNotFoundError).
    cmd = [
        claude_bin(),
        "-p",
        "--append-system-prompt", system,
        "--model", model,
        "--output-format", "text",
        "--allowedTools", "",  # locked: reasoning+JSON only, no tools (injection guard)
    ]
    try:
        result = subprocess.run(cmd, input=user_msg, capture_output=True,
                                  text=True, timeout=180, encoding="utf-8")
        if result.returncode != 0:
            print(f"[ANALYZE {role} ERR] rc={result.returncode}\n"
                   f"{result.stderr[:1500]}", file=sys.stderr)
        return (result.stdout or "").strip()
    except FileNotFoundError as e:
        return f"(claude launch failed: {e})"
    except subprocess.TimeoutExpired:
        return f"({role} timed out)"


def build_facts_bundle(ticker: str, news_client: NewsClient,
                        tradier_client: Tradier) -> str:
    """Gather objective state to seed the analyst pass."""
    parts: list[str] = [f"# Ticker: {ticker}",
                         f"# Time: {datetime.now(ET).isoformat()}"]

    try:
        price = tradier_client.quote(ticker)
        parts.append(f"## Current price: {price}")
    except Exception as e:
        parts.append(f"## Current price: unavailable ({e})")

    close = last_close(tradier_client, ticker)
    s20 = sma(tradier_client, ticker, 20)
    s50 = sma(tradier_client, ticker, 50)
    a14 = atr(tradier_client, ticker, 14)
    parts.append(f"## Indicators")
    parts.append(f"- last_close: {close}")
    parts.append(f"- 20D SMA: {s20}")
    parts.append(f"- 50D SMA: {s50}")
    parts.append(f"- ATR(14): {a14}")

    try:
        recs = news_client.recommendations(ticker)
        if recs:
            latest = recs[0]
            parts.append(f"## Analyst recommendations ({latest.get('period')})")
            parts.append(f"- strongBuy: {latest.get('strongBuy')}, "
                          f"buy: {latest.get('buy')}, "
                          f"hold: {latest.get('hold')}, "
                          f"sell: {latest.get('sell')}, "
                          f"strongSell: {latest.get('strongSell')}")
    except Exception as e:
        parts.append(f"## Recommendations: err {e}")

    try:
        news = news_client.company_news(ticker, lookback_days=7)
        material = []
        from news import classify_material
        for n in news:
            is_mat, cat, score = classify_material(n)
            if is_mat and score >= 6:
                material.append((n.headline[:100], cat, score, n.datetime))
        if material:
            parts.append(f"## Material news (last 7d)")
            for h, c, s, ts in material[:8]:
                when = datetime.fromtimestamp(ts).strftime("%m/%d")
                parts.append(f"- [{when}/{c}/s{s}] {h}")
    except Exception as e:
        parts.append(f"## News: err {e}")

    # Check held in Webull list (proxy for "Willard's exposure")
    try:
        wl = yaml.safe_load((ROOT / "config" / "watchlist_webull.yaml").read_text())
        held_margin = set(wl.get("holdings_margin", []) or [])
        held_ira = set(wl.get("holdings_ira", []) or [])
        if ticker in held_margin or ticker in held_ira:
            account = "margin" if ticker in held_margin else "IRA"
            parts.append(f"## Willard's book: HELD in Webull {account}")
    except Exception:
        pass

    return "\n".join(parts)


def parse_trade_json(synth_text: str) -> dict | None:
    m = TRADE_JSON_RE.search(synth_text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def execute_if_go(trade: dict, tradier_client: Tradier,
                   tg: TelegramBot | None) -> tuple[bool, str]:
    """Stage + auto_submit OTOCO if verdict=GO. Sandbox-only."""
    if trade.get("verdict") != "GO":
        return False, f"verdict={trade.get('verdict')}, no execute"
    if not tradier_client.cfg.is_sandbox:
        return False, "production env — refuse autonomous execute from /analyze"
    if trade.get("risk_verdict") == "REJECT":
        return False, "risk role rejected"

    needed = ["ticker", "side", "qty", "limit_price", "stop_price", "take_price"]
    for f in needed:
        if trade.get(f) is None:
            return False, f"missing {f}"
    if trade["side"] != "buy":
        return False, "auto-execute only supports buy side for now"

    governor_cfg = yaml.safe_load((ROOT / "config" / "governor.yaml").read_text())
    governor = Governor(governor_cfg, LOGS / "governor_state.json")

    thesis = (f"deep_analyze {trade.get('strategy', '?')} "
                f"conf {trade.get('confidence', '?')}/10 | "
                f"{trade.get('reasoning', '')[:120]}")

    record = stage_tradier_order(
        LOGS,
        ticker=trade["ticker"],
        kind="dip_buy",
        price=float(trade["limit_price"]),
        trigger=float(trade["limit_price"]),
        thesis=thesis,
        stop_pct=(float(trade["limit_price"]) - float(trade["stop_price"]))
                  / float(trade["limit_price"]),
        take_pct=(float(trade["take_price"]) - float(trade["limit_price"]))
                  / float(trade["limit_price"]),
    )
    # Override with synthesizer-specified values
    record["qty"] = int(trade["qty"])
    record["limit_price"] = float(trade["limit_price"])
    record["stop_price"] = float(trade["stop_price"])
    record["take_price"] = float(trade["take_price"])
    record["summary"] = (f"BUY {record['qty']} {record['ticker']} @ "
                          f"limit {record['limit_price']:.2f} "
                          f"(stop {record['stop_price']:.2f} / "
                          f"take {record['take_price']:.2f}) [DEEP_ANALYZE]")

    pending_path = LOGS / "tradier_pending.jsonl"
    records: list[dict] = []
    if pending_path.exists():
        for line in pending_path.read_text(encoding="utf-8").strip().split("\n"):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except Exception:
                    pass
    for r in records:
        if r["order_id"] == record["order_id"]:
            r.update(record)
    with pending_path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")

    result = auto_submit(LOGS, record["order_id"], tradier_client, governor)
    if result["ok"]:
        msg = (f"🤖 Auto-executed from /analyze:\n"
                f"{record['summary']}\nresult: {result['message']}")
    else:
        msg = (f"🚫 /analyze auto-exec blocked: {result['message']}")
    if tg:
        tg.send_text(msg, markdown=False)
    return result["ok"], result.get("message", "")


def run_pipeline(ticker: str, send_telegram: bool = False,
                  auto_execute: bool = False) -> dict:
    nc = NewsClient()
    tc = Tradier()

    facts = build_facts_bundle(ticker, nc, tc)
    print(f"[ANALYZE] facts gathered for {ticker} ({len(facts)} chars)")

    transcript: dict[str, str] = {"facts": facts}

    # Pass 1: analyst
    print(f"[ANALYZE] analyst pass...")
    transcript["analyst"] = invoke_role("analyst", facts)
    print(f"  analyst: {len(transcript['analyst'])} chars")

    # Pass 2: researcher (sees facts + analyst)
    print(f"[ANALYZE] researcher pass...")
    transcript["researcher"] = invoke_role("researcher",
        f"## Facts\n{facts}\n\n## Analyst output\n{transcript['analyst']}")
    print(f"  researcher: {len(transcript['researcher'])} chars")

    # Pass 3: trader
    print(f"[ANALYZE] trader pass...")
    transcript["trader"] = invoke_role("trader",
        f"## Facts\n{facts}\n\n## Analyst\n{transcript['analyst']}\n\n"
        f"## Researcher\n{transcript['researcher']}")
    print(f"  trader: {len(transcript['trader'])} chars")

    # Pass 4: risk
    print(f"[ANALYZE] risk pass...")
    transcript["risk"] = invoke_role("risk",
        f"## Facts\n{facts}\n\n## Trader proposal\n{transcript['trader']}\n\n"
        f"## Researcher context\n{transcript['researcher']}")
    print(f"  risk: {len(transcript['risk'])} chars")

    # Pass 5: synthesizer
    print(f"[ANALYZE] synthesizer pass...")
    transcript["synthesizer"] = invoke_role("synthesizer",
        f"## Analyst\n{transcript['analyst']}\n\n"
        f"## Researcher\n{transcript['researcher']}\n\n"
        f"## Trader\n{transcript['trader']}\n\n"
        f"## Risk\n{transcript['risk']}")
    print(f"  synthesizer: {len(transcript['synthesizer'])} chars")

    trade_spec = parse_trade_json(transcript["synthesizer"])

    record = {
        "ts": time.time(),
        "ticker": ticker.upper(),
        "transcript": transcript,
        "verdict": transcript["synthesizer"],
        "trade_spec": trade_spec,
        "auto_execute_requested": auto_execute,
    }
    ANALYZE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with ANALYZE_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    tg: TelegramBot | None = None
    if send_telegram:
        try:
            tg = TelegramBot()
            # Strip the JSON block from Telegram-visible markdown
            visible = TRADE_JSON_RE.sub("", transcript["synthesizer"]).strip()
            tg.send_text(f"🧩 /analyze {ticker}\n\n{visible}",
                          markdown=False)
        except Exception as e:
            print(f"[ANALYZE TG ERR] {e}")
            tg = None

    if auto_execute:
        if trade_spec is None:
            print("[ANALYZE] no trade_spec parsed — refusing autonomous exec")
            if tg:
                tg.send_text(f"⚠️ /analyze {ticker}: no trade_spec parsed, "
                              f"no autonomous order placed.", markdown=False)
        else:
            ok, msg = execute_if_go(trade_spec, tc, tg)
            record["auto_execute_result"] = {"ok": ok, "message": msg}
            print(f"[ANALYZE AUTO] {ticker}: ok={ok} {msg}")

    return record


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("ticker")
    p.add_argument("--telegram", action="store_true",
                    help="Send synthesized verdict to Telegram")
    p.add_argument("--auto-execute", action="store_true",
                    help="If verdict=GO + sandbox + risk APPROVE, fire OTOCO autonomously")
    args = p.parse_args()
    rec = run_pipeline(args.ticker.upper(),
                        send_telegram=args.telegram,
                        auto_execute=args.auto_execute)
    print("\n=== VERDICT ===")
    print(rec["verdict"])
    if rec.get("auto_execute_result"):
        print(f"\n=== AUTO-EXECUTE ===")
        print(rec["auto_execute_result"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
