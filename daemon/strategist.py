"""Strategist — deep reasoning agent (Sonnet) with multi-mode firing.

Modes:
  open       — 08:30 ET pre-market brief
  close      — 17:00 ET post-close review
  escalated  — tactical supervisor flagged unusual situation

The strategist polls logs/.strategist_escalate.json every 60s. On either
scheduled time or escalation flag, fires one cycle, clears the flag.

Output: morning/closing brief to Telegram + JSON actions applied (telegram_note,
adjust_threshold, tune_param, pause_track, log_learning).

Replaces former daily_strategist.py.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

import knowledge  # noqa: E402
from claude_cli import claude_bin  # noqa: E402
from performance_lib import compact_summary as performance_summary  # noqa: E402
from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig as _TC  # noqa: E402

CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
CLAUDE_PROMPTS = ROOT / "claude"
RESEARCH = ROOT / "research"
STRATEGIST_LOG = LOGS / "strategist.jsonl"
ESCALATE_FLAG = LOGS / ".strategist_escalate.json"

ET = ZoneInfo("America/New_York")
OPEN_FIRE_TIME = dtime(8, 30)
CLOSE_FIRE_TIME = dtime(17, 0)
ESCALATION_POLL_SECONDS = 60

BRIEF_RE = re.compile(r"<<<BRIEF>>>\s*(.*?)\s*<<<END_BRIEF>>>", re.DOTALL)
JSON_RE = re.compile(r"<<<STRATEGIST_JSON>>>\s*(\{.*?\})\s*<<<END>>>", re.DOTALL)
CODEBLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def today_unix_start_et() -> float:
    now_et = datetime.now(ET)
    start = datetime.combine(now_et.date(), dtime(0, 0), tzinfo=ET)
    return start.timestamp()


def tail_jsonl(path: Path, n: int = 200) -> list[dict]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").strip().split("\n")
    out: list[dict] = []
    for line in lines[-n:]:
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def filter_since(records: list[dict], cutoff_ts: float) -> list[dict]:
    return [r for r in records if r.get("ts", 0) >= cutoff_ts]


def safe_read(path: Path, max_chars: int = 6000) -> str:
    if not path.exists():
        return "(missing)"
    text = path.read_text(encoding="utf-8")
    return text if len(text) <= max_chars else text[-max_chars:]


def build_context(mode: str, escalate_reason: str = "") -> str:
    cutoff = today_unix_start_et()
    now_et = datetime.now(ET).isoformat()

    decisions_all = tail_jsonl(LOGS / "decisions.jsonl", 500)
    decisions_today = filter_since(decisions_all, cutoff)
    decisions_30d = decisions_all[-100:]
    news = filter_since(tail_jsonl(LOGS / "news_feed.jsonl", 500), cutoff)
    sup_cycles = filter_since(tail_jsonl(LOGS / "supervisor.jsonl", 100), cutoff)
    alerts = filter_since(tail_jsonl(LOGS / "alerts.jsonl", 100), cutoff)
    suggestions = filter_since(tail_jsonl(LOGS / "suggestions.jsonl", 100), cutoff)

    parts: list[str] = [
        f"# Mode: {mode}",
        f"# Current time: {now_et}",
    ]
    if mode == "escalated" and escalate_reason:
        parts.append(f"# Escalation reason:\n{escalate_reason}\n")

    parts.append(f"# Today's decisions ({len(decisions_today)})\n```json\n"
                  f"{json.dumps(decisions_today, indent=1)[:4000]}\n```\n")

    parts.append(f"# Today's news_feed ({len(news)} catalysts)\n```json\n"
                  f"{json.dumps([{'t': n['ticker'], 'h': n['headline'][:100], 'c': n.get('category'), 's': n.get('score')} for n in news], indent=1)[:5000]}\n```\n")

    parts.append(f"# Today's tactical supervisor cycles ({len(sup_cycles)})\n"
                  f"```json\n{json.dumps([{'ts': s.get('ts'), 'summary': (s.get('parsed') or {}).get('summary', '')} for s in sup_cycles], indent=1)[:3000]}\n```\n")

    parts.append(f"# Today's Webull suggestions ({len(suggestions)})\n```json\n"
                  f"{json.dumps(suggestions, indent=1)[:2000]}\n```\n")

    parts.append(f"# Today's price alerts ({len(alerts)})\n```json\n"
                  f"{json.dumps(alerts, indent=1)[:2000]}\n```\n")

    parts.append(f"# Last-30-day decisions trend\n```json\n"
                  f"{json.dumps([{'ts': d.get('ts'), 't': d.get('ticker'), 'side': d.get('side'), 'qty': d.get('qty') or d.get('qty_suggested'), 'track': d.get('track'), 'kind': d.get('kind')} for d in decisions_30d], indent=1)[:3000]}\n```\n")

    parts.append(f"# governor_state.json\n```json\n"
                  f"{safe_read(LOGS / 'governor_state.json', 500)}\n```\n")

    # Live per-strategy performance from Tradier
    try:
        _client = Tradier(_TC.from_env())
        perf = performance_summary(_client, max_chars=2200)
        parts.append(f"# Live Tradier performance\n{perf}\n")
    except Exception as e:
        parts.append(f"# Live Tradier performance\n(unavailable: {e})\n")

    for fname in ("watchlist_tradier.yaml", "watchlist_webull.yaml",
                   "governor.yaml", "strategy_womack.yaml", "strategy_pead.yaml"):
        parts.append(f"# config/{fname}\n```yaml\n"
                      f"{safe_read(CONFIG / fname, 2000)}\n```\n")

    parts.append(f"# research/INDEX.md\n{safe_read(RESEARCH / 'INDEX.md', 3000)}\n")
    parts.append(f"# research/strategies/womack.md\n"
                  f"{safe_read(RESEARCH / 'strategies' / 'womack.md', 3000)}\n")
    parts.append(f"# research/strategies/pead.md\n"
                  f"{safe_read(RESEARCH / 'strategies' / 'pead.md', 3000)}\n")
    parts.append(f"# research/strategies/news_event.md\n"
                  f"{safe_read(RESEARCH / 'strategies' / 'news_event.md', 3000)}\n")

    # RAG: retrieve past learnings relevant to today's tickers + news
    query_bits = [n.get("ticker", "") for n in news[:30]]
    query_bits += [n.get("headline", "")[:80] for n in news[:15]]
    query_bits += [d.get("ticker", "") for d in decisions_today]
    if escalate_reason:
        query_bits.append(escalate_reason)
    kb = knowledge.retrieve_context_block(" ".join(query_bits), k=5)
    if kb:
        parts.append(kb)

    return "\n".join(parts)


def invoke_claude(system_prompt: str, user_msg: str,
                   model: str = "sonnet") -> str:
    # user_msg via STDIN — large context as argv hits the Windows
    # ~32KB command-line limit (WinError 206 / FileNotFoundError).
    cmd = [
        claude_bin(),
        "-p",
        "--append-system-prompt", system_prompt,
        "--model", model,
        "--output-format", "text",
        "--allowedTools", "",  # locked: reasoning+JSON only, no tools (injection guard)
    ]
    try:
        result = subprocess.run(cmd, input=user_msg, capture_output=True,
                                  text=True, timeout=300, encoding="utf-8")
        if result.returncode != 0:
            print(f"[STRAT ERR] rc={result.returncode}\n{result.stderr[:2000]}",
                   file=sys.stderr)
        return result.stdout or ""
    except FileNotFoundError as e:
        print(f"[STRAT ERR] launch failed for {cmd[0]!r}: {e}",
              file=sys.stderr)
        return ""
    except subprocess.TimeoutExpired:
        print("[STRAT ERR] timeout", file=sys.stderr)
        return ""


def parse_response(text: str) -> tuple[str, dict | None]:
    brief = ""
    m = BRIEF_RE.search(text)
    if m:
        brief = m.group(1).strip()

    parsed: dict | None = None
    for regex in (JSON_RE, CODEBLOCK_RE):
        for jm in regex.finditer(text):
            try:
                obj = json.loads(jm.group(1))
                if isinstance(obj, dict) and "actions" in obj:
                    parsed = obj
                    break
            except Exception:
                continue
        if parsed:
            break
    return brief, parsed


def apply_action(action: dict, tg: TelegramBot | None,
                  mode: str) -> tuple[bool, str]:
    t = action.get("type")
    if t == "telegram_note":
        msg = action.get("message", "").strip()
        if not msg or not tg:
            return False, "empty/no tg"
        prefix = "🌅" if mode == "open" else ("🌆" if mode == "close" else "🚨")
        tg.send_text(f"{prefix} Strategist: {msg}", markdown=False)
        return True, "sent"

    if t == "pause_track":
        track = action.get("track")
        reason = action.get("reason", "strategist")
        if track == "tradier":
            (LOGS / ".pause_tradier").write_text(json.dumps({
                "ts": time.time(),
                "reason": f"strategist ({mode}): {reason}",
            }))
            return True, f"paused: {reason}"
        return False, f"unknown track {track}"

    if t == "log_learning":
        topic = action.get("topic", "").strip()
        body = action.get("body", "").strip()
        if not topic or not body:
            return False, "missing topic/body"
        from learning_dedup import is_duplicate_learning
        dup = is_duplicate_learning(topic, body)
        if dup:
            return False, f"skipped — duplicate of {dup}"
        safe_topic = "".join(c if c.isalnum() or c in "-_" else "_"
                              for c in topic.lower())[:60]
        stamp = date.today().isoformat()
        fname = f"{stamp}_{safe_topic}.md"
        path = RESEARCH / "learnings" / fname
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path = path.with_name(f"{stamp}_{safe_topic}_{int(time.time())}.md")
        path.write_text(f"# {topic}\n\n_From strategist ({mode}) on {stamp}._\n\n{body}\n",
                         encoding="utf-8")
        idx = RESEARCH / "INDEX.md"
        if idx.exists():
            text = idx.read_text(encoding="utf-8")
            row = f"| {stamp} | {topic} | [{fname}](learnings/{fname}) |"
            header = "| Date | Topic | Doc |\n|------|-------|-----|"
            if header in text:
                text = text.replace(header, header + "\n" + row)
                idx.write_text(text, encoding="utf-8")
        return True, f"learning {fname}"

    if t == "adjust_threshold":
        ticker = action.get("ticker", "").upper()
        field = action.get("field")
        new_val = action.get("new_value")
        if not (ticker and field and new_val is not None):
            return False, "missing fields"
        for fname in ("watchlist_tradier.yaml", "watchlist_webull.yaml"):
            path = CONFIG / fname
            wl = yaml.safe_load(path.read_text())
            for kind in ("dip_buy", "bounce", "profit_take"):
                for entry in wl.get(kind, []) or []:
                    if entry.get("ticker") == ticker:
                        entry[field] = new_val
                        path.write_text(yaml.safe_dump(wl, sort_keys=False))
                        return True, f"{ticker}.{field}={new_val} in {fname}"
        return False, f"{ticker} not in any watchlist"

    if t == "deep_analyze":
        ticker = action.get("ticker", "").upper()
        if not ticker:
            return False, "missing ticker"
        auto_execute = bool(action.get("auto_execute", False))
        import subprocess as _sp
        venv_py = str(ROOT / ".venv" / "Scripts" / "python.exe")
        script = str(ROOT / "daemon" / "analyze_ticker.py")
        cmd_args = [venv_py, "-u", script, ticker, "--telegram"]
        if auto_execute:
            cmd_args.append("--auto-execute")
        try:
            _sp.Popen(cmd_args, cwd=str(ROOT),
                       stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                       creationflags=getattr(_sp, "DETACHED_PROCESS", 0))
            tag = "+auto" if auto_execute else "advisory"
            return True, f"deep_analyze {ticker} dispatched ({tag})"
        except Exception as e:
            return False, f"deep_analyze spawn err: {e}"

    if t == "tune_param":
        cfg_name = action.get("config", "")
        key = action.get("key", "")
        new_val = action.get("new_value")
        if not (cfg_name and key and new_val is not None):
            return False, "missing fields"
        path = CONFIG / cfg_name
        if not path.exists():
            return False, f"no such config {cfg_name}"
        raw = yaml.safe_load(path.read_text())
        if key not in raw:
            return False, f"key {key} not in {cfg_name}"
        old = raw[key]
        raw[key] = new_val
        path.write_text(yaml.safe_dump(raw, sort_keys=False))
        return True, f"{cfg_name}.{key}: {old} -> {new_val}"

    return False, f"unknown type {t}"


def cycle(mode: str, tg: TelegramBot | None,
            escalate_reason: str = "") -> dict:
    sys_prompt = (CLAUDE_PROMPTS / "strategist_prompt.md").read_text(encoding="utf-8")
    ctx = build_context(mode, escalate_reason)
    print(f"[STRAT/{mode}] context {len(ctx)} chars, invoking Sonnet...")
    raw = invoke_claude(sys_prompt, ctx, model="sonnet")
    print(f"[STRAT/{mode}] response {len(raw)} chars")

    brief, parsed = parse_response(raw)
    result: dict = {
        "ts": time.time(),
        "mode": mode,
        "escalate_reason": escalate_reason,
        "context_chars": len(ctx),
        "raw_chars": len(raw),
        "brief": brief,
        "parsed": parsed,
        "applied": [],
    }

    if brief and tg:
        tg.send_text(brief, markdown=False)

    if parsed:
        for a in parsed.get("actions", []):
            ok, msg = apply_action(a, tg, mode)
            result["applied"].append({"action": a, "ok": ok, "result": msg})
            print(f"[STRAT/{mode} ACTION] {a.get('type')} ok={ok}: {msg}")

    STRATEGIST_LOG.parent.mkdir(parents=True, exist_ok=True)
    with STRATEGIST_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result) + "\n")
    return result


def daemon_loop() -> None:
    print(f"[BOOT] strategist. Fires at {OPEN_FIRE_TIME} ET and "
           f"{CLOSE_FIRE_TIME} ET market days. Escalation polled every "
           f"{ESCALATION_POLL_SECONDS}s.")
    try:
        tg = TelegramBot()
    except RuntimeError:
        tg = None

    fired_open: date | None = None
    fired_close: date | None = None

    while True:
        now_et = datetime.now(ET)

        # Escalation flag check
        if ESCALATE_FLAG.exists():
            try:
                flag = json.loads(ESCALATE_FLAG.read_text())
                reason = flag.get("reason", "no reason")
            except Exception:
                reason = "unparsable flag"
            try:
                ESCALATE_FLAG.unlink()
            except Exception:
                pass
            print(f"[STRAT ESCALATION] {reason}")
            try:
                cycle("escalated", tg, escalate_reason=reason)
            except Exception as e:
                print(f"[STRAT ESC ERR] {e}", file=sys.stderr)

        # Scheduled open brief
        if (now_et.weekday() < 5
                and now_et.time() >= OPEN_FIRE_TIME
                and now_et.time() < CLOSE_FIRE_TIME
                and fired_open != now_et.date()):
            try:
                cycle("open", tg)
            except Exception as e:
                print(f"[STRAT OPEN ERR] {e}", file=sys.stderr)
            fired_open = now_et.date()

        # Scheduled close brief
        if (now_et.weekday() < 5
                and now_et.time() >= CLOSE_FIRE_TIME
                and fired_close != now_et.date()):
            try:
                cycle("close", tg)
            except Exception as e:
                print(f"[STRAT CLOSE ERR] {e}", file=sys.stderr)
            fired_close = now_et.date()

        time.sleep(ESCALATION_POLL_SECONDS)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--now", action="store_true",
                    help="Run cycle immediately (mode required)")
    p.add_argument("--mode", choices=["open", "close", "escalated"],
                    default="close")
    p.add_argument("--reason", default="manual --now invocation")
    args = p.parse_args()
    if args.now:
        try:
            tg = TelegramBot()
        except RuntimeError:
            tg = None
        cycle(args.mode, tg, escalate_reason=args.reason)
    else:
        daemon_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
