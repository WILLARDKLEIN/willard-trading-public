"""Agentic supervisor — periodic Claude review over deterministic daemons.

Every SUPERVISE_MINUTES (default 15), the supervisor:
1. Gathers state from logs/*.{json,jsonl} and config/*.yaml
2. Invokes `claude` CLI (Willard's installed Claude Code) in headless mode
   with the supervisor system prompt + current context as the user message
3. Parses the returned JSON between <<<SUPERVISOR_JSON>>> markers
4. Applies actions:
     staged_tradier   -> append to watchlist_tradier.yaml
     staged_webull    -> append to watchlist_webull.yaml
     adjust_threshold -> edit existing entry
     telegram_note    -> send free-text message
     pause_track      -> write flag file the monitor checks
5. Logs full cycle to logs/supervisor.jsonl

Uses subprocess to invoke `claude` so it inherits Willard's existing auth.
No Anthropic API key needed.

Run: .venv\\Scripts\\python.exe daemon\\supervisor.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

import yaml
from dotenv import load_dotenv

import knowledge
from claude_cli import claude_bin
from telegram_bot import TelegramBot

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
CLAUDE_PROMPTS = ROOT / "claude"
RESEARCH = ROOT / "research"
SECRETS = ROOT / "secrets" / ".env"
SUPERVISOR_LOG = LOGS / "supervisor.jsonl"
PAUSE_FLAG = LOGS / ".pause_tradier"
READ_DOC_QUEUE = LOGS / ".supervisor_read_doc.json"

ET = ZoneInfo("America/New_York")
SUPERVISE_MINUTES_RTH = 15
SUPERVISE_MINUTES_OFF = 60
TG_DEDUP_PATH = LOGS / ".supervisor_tg_seen.json"
TG_DEDUP_HOURS = 6
TRADIER_WATCHLIST_MAX = 25      # cap on supervisor-curated autonomous names
TRADIER_ENTRY_TTL_DAYS = 14     # supervisor-added entries prune after this
MARKER_RE = re.compile(r"<<<SUPERVISOR_JSON>>>\s*(\{.*?\})\s*<<<END>>>", re.DOTALL)
CODEBLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
BARE_RE = re.compile(r"(\{[^{}]*\"actions\"[^{}]*\[.*?\][^{}]*\})", re.DOTALL)


def in_market_hours() -> bool:
    now = datetime.now(ET)
    if now.weekday() >= 5:
        return False
    return dtime(9, 30) <= now.time() <= dtime(16, 0)


def _normalize_msg(msg: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", msg.lower())


def _load_tg_seen() -> dict:
    if not TG_DEDUP_PATH.exists():
        return {}
    try:
        return json.loads(TG_DEDUP_PATH.read_text())
    except Exception:
        return {}


def _save_tg_seen(seen: dict) -> None:
    TG_DEDUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    TG_DEDUP_PATH.write_text(json.dumps(seen))


def _check_and_record_tg(msg: str) -> tuple[bool, str]:
    """Return (is_dup, msg_for_log). Prunes expired entries."""
    h = hashlib.sha1(_normalize_msg(msg).encode()).hexdigest()[:16]
    seen = _load_tg_seen()
    cutoff = time.time() - TG_DEDUP_HOURS * 3600
    seen = {k: v for k, v in seen.items() if v > cutoff}
    if h in seen:
        mins_ago = int((time.time() - seen[h]) / 60)
        _save_tg_seen(seen)
        return True, f"dup ({mins_ago}m ago)"
    seen[h] = time.time()
    _save_tg_seen(seen)
    return False, "new"


def tail_jsonl(path: Path, n: int) -> list[dict]:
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


def safe_read(path: Path, max_chars: int = 4000) -> str:
    if not path.exists():
        return "(missing)"
    text = path.read_text(encoding="utf-8")
    return text if len(text) <= max_chars else text[-max_chars:]


def gather_context() -> str:
    """Build the user message: dense, terse, all relevant state."""
    sections: list[str] = []

    sections.append(f"# Cycle time\n{datetime.now(ET).isoformat()} ET\n")

    sections.append("# Current heat map (logs/state.json)\n```json\n"
                    f"{safe_read(LOGS / 'state.json', 6000)}\n```\n")

    feed = tail_jsonl(LOGS / "news_feed.jsonl", 50)
    if feed:
        compact = [{"t": f["ticker"], "h": f["headline"][:120],
                     "c": f.get("category"), "s": f.get("score")}
                    for f in feed]
        sections.append(f"# Recent material news (last {len(compact)})\n"
                        f"```json\n{json.dumps(compact, indent=1)}\n```\n")
    else:
        sections.append("# Recent material news\n(empty)\n")

    alerts = tail_jsonl(LOGS / "alerts.jsonl", 30)
    if alerts:
        compact = [{"t": a.get("ticker"), "k": a.get("kind"),
                     "title": a.get("title")} for a in alerts]
        sections.append(f"# Recent price alerts\n```json\n"
                        f"{json.dumps(compact, indent=1)}\n```\n")

    decisions = tail_jsonl(LOGS / "decisions.jsonl", 20)
    if decisions:
        compact = [{"t": d.get("ticker"), "side": d.get("side"),
                     "qty": d.get("qty") or d.get("qty_suggested"),
                     "track": d.get("track")}
                    for d in decisions]
        sections.append(f"# Recent decisions\n```json\n"
                        f"{json.dumps(compact, indent=1)}\n```\n")

    gov_state = LOGS / "governor_state.json"
    sections.append(f"# Track A governor state\n```json\n"
                    f"{safe_read(gov_state)}\n```\n")

    for fname in ("watchlist_tradier.yaml", "watchlist_webull.yaml",
                   "governor.yaml", "thresholds.yaml"):
        sections.append(f"# config/{fname}\n```yaml\n"
                        f"{safe_read(CONFIG / fname, 3000)}\n```\n")

    # Research INDEX always available
    sections.append(f"# research/INDEX.md\n"
                    f"{safe_read(RESEARCH / 'INDEX.md', 4000)}\n")

    # RAG: retrieve past learnings relevant to this cycle's tickers + news
    query_bits = [f.get("ticker", "") for f in feed[:30]]
    query_bits += [f.get("headline", "")[:80] for f in feed[:15]]
    kb = knowledge.retrieve_context_block(" ".join(query_bits), k=5)
    if kb:
        sections.append(kb)

    # Recent telegram notes YOU already sent — do not repeat these
    prior = tail_jsonl(SUPERVISOR_LOG, 8)
    recent_notes: list[str] = []
    cutoff = time.time() - TG_DEDUP_HOURS * 3600
    for cyc in prior:
        if cyc.get("ts", 0) < cutoff:
            continue
        for app in cyc.get("applied", []) or []:
            act = app.get("action", {})
            if act.get("type") == "telegram_note" and app.get("ok"):
                m = act.get("message", "").strip()
                if m:
                    recent_notes.append(m[:240])
    if recent_notes:
        sections.append("# Telegram notes you already sent (last 6h) — DO NOT repeat\n"
                        + "\n".join(f"- {n}" for n in recent_notes[-10:]) + "\n")

    # Honor pending read_doc requests from prior cycle
    if READ_DOC_QUEUE.exists():
        try:
            requested = json.loads(READ_DOC_QUEUE.read_text())
            for path in requested:
                docpath = ROOT / path
                if docpath.exists() and docpath.is_relative_to(RESEARCH):
                    sections.append(f"# {path}\n{safe_read(docpath, 5000)}\n")
            READ_DOC_QUEUE.unlink()
        except Exception as e:
            print(f"[CTX] read_doc queue err: {e}")

    return "\n".join(sections)


def invoke_claude(system_prompt: str, user_msg: str,
                   model: str = "haiku") -> str:
    """Run `claude -p '<msg>' --append-system-prompt '<sys>'` and return stdout.

    --print mode = non-interactive. Uses Willard's Claude Code auth.
    """
    # user_msg goes via STDIN, not argv — the context is large and an
    # over-long argv hits the Windows ~32KB command-line limit
    # (WinError 206, which surfaces as FileNotFoundError).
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
                                  text=True, timeout=180, encoding="utf-8")
        if result.returncode != 0:
            print(f"[CLAUDE ERR] rc={result.returncode}\n{result.stderr[:2000]}",
                   file=sys.stderr)
        return result.stdout or ""
    except FileNotFoundError as e:
        print(f"[CLAUDE ERR] launch failed for {cmd[0]!r}: {e}",
              file=sys.stderr)
        return ""
    except subprocess.TimeoutExpired:
        print("[CLAUDE ERR] timeout", file=sys.stderr)
        return ""


def parse_response(text: str) -> dict | None:
    for regex in (MARKER_RE, CODEBLOCK_RE, BARE_RE):
        for m in regex.finditer(text):
            candidate = m.group(1)
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict) and "actions" in obj:
                    return obj
            except Exception:
                continue
    return None


def apply_action(action: dict, tg: TelegramBot | None) -> tuple[bool, str]:
    t = action.get("type")
    if t == "telegram_note":
        msg = action.get("message", "").strip()
        if not msg or not tg:
            return False, "empty or telegram disabled"
        is_dup, dup_info = _check_and_record_tg(msg)
        if is_dup:
            return False, f"suppressed {dup_info}"
        tg.send_text(f"🧠 *Supervisor:* {msg}")
        return True, "sent"

    if t == "pause_track":
        track = action.get("track")
        reason = action.get("reason", "no reason given")
        if track == "tradier":
            PAUSE_FLAG.write_text(json.dumps({
                "ts": time.time(),
                "reason": reason,
            }))
            return True, f"paused tradier: {reason}"
        return False, f"unknown track {track}"

    if t in ("staged_tradier", "staged_webull"):
        fname = ("watchlist_tradier.yaml" if t == "staged_tradier"
                 else "watchlist_webull.yaml")
        return _append_watchlist(fname, action)

    if t == "adjust_threshold":
        return _adjust_threshold(action)

    if t == "log_learning":
        return _log_learning(action)

    if t == "read_doc":
        return _queue_read_doc(action)

    if t == "escalate_strategist":
        return _escalate_strategist(action)

    return False, f"unknown action type {t}"


def _escalate_strategist(action: dict) -> tuple[bool, str]:
    reason = action.get("reason", "").strip()
    if not reason:
        return False, "missing reason"
    flag_path = LOGS / ".strategist_escalate.json"
    flag_path.parent.mkdir(parents=True, exist_ok=True)
    flag_path.write_text(json.dumps({
        "ts": time.time(),
        "reason": reason,
        "source": "tactical_supervisor",
    }))
    return True, f"escalated: {reason}"


def _log_learning(action: dict) -> tuple[bool, str]:
    topic = action.get("topic", "").strip()
    body = action.get("body", "").strip()
    if not topic or not body:
        return False, "missing topic or body"
    from learning_dedup import is_duplicate_learning
    dup = is_duplicate_learning(topic, body)
    if dup:
        return False, f"skipped — duplicate of {dup}"
    safe_topic = "".join(c if c.isalnum() or c in "-_" else "_"
                          for c in topic.lower())[:60]
    if not safe_topic:
        return False, "topic produced empty filename"
    from datetime import date
    stamp = date.today().isoformat()
    fname = f"{stamp}_{safe_topic}.md"
    path = RESEARCH / "learnings" / fname
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path = path.with_name(f"{stamp}_{safe_topic}_{int(time.time())}.md")
    path.write_text(f"# {topic}\n\n{body}\n", encoding="utf-8")

    # Update INDEX.md learnings table
    idx = RESEARCH / "INDEX.md"
    if idx.exists():
        text = idx.read_text(encoding="utf-8")
        marker = "## Learnings (research/learnings/)"
        if marker in text:
            new_row = f"| {stamp} | {topic} | [{fname}](learnings/{fname}) |"
            header_line = "| Date | Topic | Doc |\n|------|-------|-----|"
            if header_line in text:
                text = text.replace(header_line,
                                     header_line + "\n" + new_row)
            idx.write_text(text, encoding="utf-8")

    return True, f"learning saved: {fname}"


def _queue_read_doc(action: dict) -> tuple[bool, str]:
    path = action.get("path", "").strip()
    if not path or not path.startswith("research/"):
        return False, "path must be under research/"
    docpath = ROOT / path
    if not docpath.exists():
        return False, f"missing {path}"
    queued: list[str] = []
    if READ_DOC_QUEUE.exists():
        try:
            queued = json.loads(READ_DOC_QUEUE.read_text())
        except Exception:
            queued = []
    if path not in queued:
        queued.append(path)
    READ_DOC_QUEUE.parent.mkdir(parents=True, exist_ok=True)
    READ_DOC_QUEUE.write_text(json.dumps(queued))
    return True, f"will inject {path} next cycle"


def _append_watchlist(fname: str, action: dict) -> tuple[bool, str]:
    ticker = action.get("ticker", "").upper()
    kind = action.get("kind")
    trigger = action.get("trigger")
    if not ticker or kind not in ("dip_buy", "bounce", "profit_take") or not trigger:
        return False, "missing fields"

    path = CONFIG / fname
    wl = yaml.safe_load(path.read_text())
    entries = wl.setdefault(kind, []) or []
    if any(e.get("ticker") == ticker for e in entries):
        return False, f"{ticker} already in {kind}"

    new_entry = {"ticker": ticker, "trigger": float(trigger),
                  "thesis": action.get("thesis", "supervisor-added")}
    if fname == "watchlist_tradier.yaml":
        new_entry["stop_pct"] = float(action.get("stop_pct", 0.08))
        new_entry["take_pct"] = float(action.get("take_pct", 0.15))
        new_entry["added_ts"] = time.time()
        # Cap the curated list — evict the oldest supervisor-added entry
        # (entries without added_ts are user-curated and never evicted).
        if len(entries) >= TRADIER_WATCHLIST_MAX:
            evictable = sorted((e for e in entries if e.get("added_ts", 0) > 0),
                                key=lambda e: e["added_ts"])
            if evictable:
                entries.remove(evictable[0])
    if kind == "profit_take" and "action" in action:
        new_entry["action"] = action["action"]
    entries.append(new_entry)
    wl[kind] = entries
    path.write_text(yaml.safe_dump(wl, sort_keys=False))
    return True, f"added {ticker} to {fname}/{kind}"


def prune_tradier_watchlist() -> None:
    """Drop stale supervisor-added entries from watchlist_tradier.yaml so the
    research-curated list stays fresh. Entries without added_ts are
    user-curated and exempt.
    """
    path = CONFIG / "watchlist_tradier.yaml"
    try:
        wl = yaml.safe_load(path.read_text()) or {}
    except Exception:
        return
    cutoff = time.time() - TRADIER_ENTRY_TTL_DAYS * 86400
    changed = False
    for kind in ("dip_buy", "bounce", "profit_take"):
        entries = wl.get(kind) or []
        kept = [e for e in entries
                if e.get("added_ts", 0) == 0 or e["added_ts"] >= cutoff]
        if len(kept) != len(entries):
            print(f"[PRUNE] dropped {len(entries) - len(kept)} stale "
                  f"{kind} from watchlist_tradier.yaml")
            wl[kind] = kept
            changed = True
    if changed:
        path.write_text(yaml.safe_dump(wl, sort_keys=False))


def _adjust_threshold(action: dict) -> tuple[bool, str]:
    ticker = action.get("ticker", "").upper()
    field = action.get("field")
    new_val = action.get("new_value")
    if not ticker or not field or new_val is None:
        return False, "missing fields"
    for fname in ("watchlist_tradier.yaml", "watchlist_webull.yaml"):
        path = CONFIG / fname
        wl = yaml.safe_load(path.read_text())
        for kind in ("dip_buy", "bounce", "profit_take"):
            for entry in wl.get(kind, []) or []:
                if entry.get("ticker") == ticker:
                    entry[field] = new_val
                    path.write_text(yaml.safe_dump(wl, sort_keys=False))
                    return True, f"set {ticker}.{field}={new_val} in {fname}"
    return False, f"{ticker} not found in any watchlist"


def cycle(tg: TelegramBot | None) -> dict:
    prune_tradier_watchlist()
    sys_prompt = (CLAUDE_PROMPTS / "supervisor_prompt.md").read_text(encoding="utf-8")
    ctx = gather_context()
    raw = invoke_claude(sys_prompt, ctx)
    parsed = parse_response(raw)

    result = {
        "ts": time.time(),
        "context_chars": len(ctx),
        "raw_chars": len(raw),
        "parsed": parsed,
        "applied": [],
    }

    if not parsed:
        result["error"] = "no JSON returned"
        print("[CYCLE] no parsable response")
        return result

    print(f"[CYCLE] summary: {parsed.get('summary')}")
    print(f"[CYCLE] {len(parsed.get('actions', []))} actions proposed")

    for a in parsed.get("actions", []):
        ok, msg = apply_action(a, tg)
        result["applied"].append({"action": a, "ok": ok, "result": msg})
        print(f"[ACTION] {a.get('type')} ok={ok} :: {msg}")

    SUPERVISOR_LOG.parent.mkdir(parents=True, exist_ok=True)
    with SUPERVISOR_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result) + "\n")
    return result


def main() -> int:
    load_dotenv(SECRETS)
    try:
        tg = TelegramBot()
        tg.send_text(f"🧠 Supervisor online — {SUPERVISE_MINUTES_RTH}m RTH / "
                     f"{SUPERVISE_MINUTES_OFF}m off-hours, dedup={TG_DEDUP_HOURS}h.")
    except RuntimeError as e:
        print(f"[BOOT] Telegram disabled: {e}")
        tg = None

    print(f"[BOOT] supervisor loop, RTH={SUPERVISE_MINUTES_RTH}m "
          f"OFF={SUPERVISE_MINUTES_OFF}m, weekends idle")
    while True:
        now = datetime.now(ET)
        if now.weekday() >= 5:
            # Weekend — market closed. Skip the Haiku cycle entirely,
            # just idle. No LLM spend Sat/Sun.
            time.sleep(3600)
            continue
        try:
            cycle(tg)
        except Exception as e:
            print(f"[SUPERVISOR ERR] {e}", file=sys.stderr)
        # Sleep until the next cycle is due, re-evaluating the cadence each
        # minute. A single long sleep would hold an OFF-hours (60-min)
        # interval straight across the 09:30 open, leaving the supervisor
        # idle for up to an hour at the busiest part of the day. Chunking
        # lets the RTH (15-min) cadence take over within ~1 min of the open.
        slept = 0
        while True:
            time.sleep(60)
            slept += 60
            interval = (SUPERVISE_MINUTES_RTH if in_market_hours()
                        else SUPERVISE_MINUTES_OFF)
            if slept >= interval * 60:
                break


if __name__ == "__main__":
    sys.exit(main())
