"""Free-text Telegram → claude CLI fallback.

When user types plain English (not a /command), pipe to claude with
router-mode system prompt + current state context. Reply with answer.

Caps at MAX_CHARS reply, MAX_CONTEXT context, MAX_SECONDS subprocess timeout.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
CONFIG = ROOT / "config"
CLAUDE_PROMPTS = ROOT / "claude"

import sys as _sys
_sys.path.insert(0, str(ROOT / "daemon"))
from claude_cli import claude_bin  # noqa: E402

MAX_REPLY_CHARS = 3500   # Telegram message length cap is 4096
MAX_CONTEXT_CHARS = 6000
SUBPROCESS_TIMEOUT = 90

SYSTEM_PROMPT = """You are the live Telegram router for Willard's trading system.

He just texted you a question or statement. Answer concise + actionable. Caveman style OK (fragments, drop articles). Plain text only — no markdown formatting (it breaks Telegram).

You have access to current trading state via the context block in the user message:
- Recent supervisor cycles (agentic analysis)
- Today's decisions (Webull suggestions + Tradier paper trades)
- Recent price alerts
- Current heat map (state.json)
- Recent material news

If he asks about a ticker, prefer concrete current price + position + thesis if visible. If he asks for an opinion, give one with a brief reason — no hedging filler.

If he gives an instruction that needs a state change (pause Track A, add ticker, restart daemon), tell him the exact slash command to use instead — DO NOT pretend to do it. You only reply with text.

Keep replies under 30 lines. No preamble. No "let me know if..." trailers."""


def _safe_read(path: Path, max_chars: int = 1500) -> str:
    if not path.exists():
        return "(missing)"
    text = path.read_text(encoding="utf-8")
    return text if len(text) <= max_chars else text[-max_chars:]


def _tail_jsonl(path: Path, n: int) -> list[dict]:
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


def build_context() -> str:
    parts: list[str] = []
    parts.append(f"# Current time\n{datetime.now().isoformat()}")
    parts.append(f"# Heat map\n{_safe_read(LOGS / 'state.json', 1800)}")

    sup = _tail_jsonl(LOGS / "supervisor.jsonl", 3)
    if sup:
        compact = [{"ts": s["ts"], "summary": s["parsed"]["summary"][:200]
                     if s.get("parsed") else None} for s in sup]
        parts.append(f"# Recent supervisor cycles\n{json.dumps(compact, indent=1)}")

    dec = _tail_jsonl(LOGS / "decisions.jsonl", 10)
    if dec:
        compact = [{"t": d.get("ticker"), "side": d.get("side"),
                     "qty": d.get("qty") or d.get("qty_suggested"),
                     "px": d.get("limit_price") or d.get("limit_suggested"),
                     "track": d.get("track")} for d in dec]
        parts.append(f"# Recent decisions\n{json.dumps(compact, indent=1)}")

    news = _tail_jsonl(LOGS / "news_feed.jsonl", 15)
    if news:
        compact = [{"t": n["ticker"], "h": n["headline"][:120],
                     "c": n.get("category"), "s": n.get("score")}
                    for n in news]
        parts.append(f"# Recent material news\n{json.dumps(compact, indent=1)}")

    gov = _safe_read(LOGS / "governor_state.json", 400)
    parts.append(f"# Governor state\n{gov}")

    parts.append(f"# Watchlists (truncated)\n"
                  f"## tradier\n{_safe_read(CONFIG / 'watchlist_tradier.yaml', 1200)}\n"
                  f"## webull\n{_safe_read(CONFIG / 'watchlist_webull.yaml', 1200)}")

    out = "\n\n".join(parts)
    if len(out) > MAX_CONTEXT_CHARS:
        out = out[-MAX_CONTEXT_CHARS:]
    return out


def answer(question: str) -> str:
    ctx = build_context()
    user_msg = f"{ctx}\n\n# Willard's text\n{question}"

    # user_msg via STDIN — large context as argv hits the Windows
    # ~32KB command-line limit (WinError 206 / FileNotFoundError).
    cmd = [
        claude_bin(),
        "-p",
        "--append-system-prompt", SYSTEM_PROMPT,
        "--model", "haiku",
        "--output-format", "text",
        "--allowedTools", "",  # locked: reasoning+JSON only, no tools (injection guard)
    ]
    try:
        result = subprocess.run(cmd, input=user_msg, capture_output=True,
                                  text=True, timeout=SUBPROCESS_TIMEOUT,
                                  encoding="utf-8")
        if result.returncode != 0:
            print(f"[LLM ERR] rc={result.returncode}\n{result.stderr[:1000]}",
                   file=sys.stderr)
            return f"(LLM err rc={result.returncode})"
        reply = (result.stdout or "").strip()
        if len(reply) > MAX_REPLY_CHARS:
            reply = reply[:MAX_REPLY_CHARS - 20] + "\n…(truncated)"
        return reply or "(empty LLM reply)"
    except subprocess.TimeoutExpired:
        return "(LLM timeout — try a more specific question)"
    except FileNotFoundError:
        return "(claude CLI not on PATH)"
    except Exception as e:
        return f"(LLM err: {e})"
