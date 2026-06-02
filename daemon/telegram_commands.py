"""Telegram slash-command dispatcher.

Pattern: text starts with '/' → parse → execute → reply text.

Commands:
    /status                  daemon health snapshot
    /positions               Tradier sandbox positions
    /trades                  today's decisions
    /news TICKER             recent material news for ticker
    /quote TICKER            current price (Tradier)
    /pause [REASON]          flip .pause_tradier flag
    /resume                  clear pause flag
    /watch TICKER PRICE      stage ticker on Webull watchlist @ trigger
    /log SIDE QTY TICKER PRICE [thesis]  journal Webull trade
    /supervisor              last supervisor cycle summary
    /alerts                  recent price alerts
    /report                  run EOD report on demand
    /analyze TICKER          multi-role deep debate (Sonnet, ~$0.50/run)
    /help                    list commands
"""
from __future__ import annotations

import json
import shlex
import time
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
PAUSE_FLAG = LOGS / ".pause_tradier"


def parse_command(text: str) -> tuple[str, list[str]]:
    text = text.strip()
    if not text.startswith("/"):
        return "", []
    parts = shlex.split(text[1:]) if " " in text else [text[1:]]
    return parts[0].lower(), parts[1:]


def execute(name: str, args: list[str], tradier_client=None) -> str:
    handler = _HANDLERS.get(name)
    if not handler:
        return (f"Unknown command /{name}. Try /help.")
    try:
        return handler(args, tradier_client)
    except Exception as e:
        return f"❌ /{name} failed: {e}"


# === Handlers ===

def _cmd_help(args, _client) -> str:
    return (
        "Commands:\n"
        "/status — daemon health\n"
        "/positions — Tradier paper positions\n"
        "/trades — today's decisions\n"
        "/news TICKER — recent material news\n"
        "/quote TICKER — current price\n"
        "/pause [reason] — pause Track A\n"
        "/resume — resume Track A\n"
        "/watch TICKER PRICE — add Webull dip-buy entry\n"
        "/log SIDE QTY TICKER PRICE — journal Webull trade (e.g. /log BUY 5 NVDA 220.5)\n"
        "/supervisor — last supervisor cycle\n"
        "/alerts — recent price alerts\n"
        "/report — run EOD report now\n"
        "/analyze TICKER — multi-role deep debate (~$0.50, ~2min)\n"
        "/performance [since] — paper P&L + per-strategy stats\n"
        "/why [hours] — decision trace: why trades did/didn't fire\n"
        "/help — this list\n\n"
        "Or text plain English — falls back to LLM analyst."
    )


def _cmd_status(args, _client) -> str:
    lines = []
    state_path = LOGS / "state.json"
    if state_path.exists():
        age = int(time.time() - state_path.stat().st_mtime)
        lines.append(f"📊 state.json: {age}s old")
    else:
        lines.append("⚠️ state.json missing")

    sup_path = LOGS / "supervisor.jsonl"
    if sup_path.exists():
        try:
            last = sup_path.read_text(encoding="utf-8").strip().split("\n")[-1]
            obj = json.loads(last)
            when = datetime.fromtimestamp(obj["ts"]).strftime("%H:%M")
            lines.append(f"🧠 supervisor [{when}]: {obj['parsed'].get('summary', '?')[:120]}")
        except Exception:
            lines.append("🧠 supervisor: unreadable")

    if PAUSE_FLAG.exists():
        try:
            p = json.loads(PAUSE_FLAG.read_text())
            lines.append(f"🚫 Track A PAUSED: {p.get('reason', '?')}")
        except Exception:
            lines.append("🚫 Track A PAUSED (no reason)")
    else:
        lines.append("✅ Track A active")

    gov_path = LOGS / "governor_state.json"
    if gov_path.exists():
        try:
            g = json.loads(gov_path.read_text())
            lines.append(f"🎚 governor: {g.get('trades_today', 0)} trades today")
        except Exception:
            pass

    return "\n".join(lines)


def _cmd_positions(args, client) -> str:
    if not client:
        return "Tradier client unavailable."
    try:
        data = client.positions()
    except Exception as e:
        return f"❌ Tradier err: {e}"
    pos = data.get("positions")
    if not pos or pos == "null":
        return "No open positions."
    items = pos.get("position", [])
    if isinstance(items, dict):
        items = [items]
    if not items:
        return "No open positions."
    lines = ["Open positions (sandbox):"]
    for p in items:
        sym = p.get("symbol")
        qty = p.get("quantity")
        cost = p.get("cost_basis")
        lines.append(f"  {sym}: {qty} sh, cost ${cost}")
    return "\n".join(lines)


def _cmd_trades(args, _client) -> str:
    p = LOGS / "decisions.jsonl"
    if not p.exists():
        return "No decisions logged."
    today = datetime.now().strftime("%Y-%m-%d")
    today_unix_start = time.mktime(time.strptime(today, "%Y-%m-%d"))
    lines = ["Today's decisions:"]
    count = 0
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("ts", 0) < today_unix_start:
            continue
        when = datetime.fromtimestamp(d["ts"]).strftime("%H:%M")
        track = d.get("track", "?")
        side = d.get("side", "?")
        qty = d.get("qty") or d.get("qty_suggested") or "?"
        ticker = d.get("ticker", "?")
        price = d.get("limit_price") or d.get("limit_suggested") or "?"
        lines.append(f"  [{when}] {track} {side} {qty} {ticker} @ {price}")
        count += 1
    if count == 0:
        return "No decisions today."
    return "\n".join(lines)


def _cmd_news(args, _client) -> str:
    if not args:
        return "Usage: /news TICKER"
    ticker = args[0].upper()
    p = LOGS / "news_feed.jsonl"
    if not p.exists():
        return "News feed empty."
    matches: list[dict] = []
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            n = json.loads(line)
        except Exception:
            continue
        if n.get("ticker") == ticker:
            matches.append(n)
    if not matches:
        return f"No material news for {ticker} in feed."
    lines = [f"Material news for {ticker} (last {min(5, len(matches))}):"]
    for n in matches[-5:]:
        when = datetime.fromtimestamp(n["datetime"]).strftime("%m/%d %H:%M")
        cat = n.get("category", "?")
        score = n.get("score", "?")
        lines.append(f"  [{when}/{cat}/s{score}] {n['headline'][:120]}")
    return "\n".join(lines)


def _cmd_quote(args, client) -> str:
    if not args:
        return "Usage: /quote TICKER"
    if not client:
        return "Tradier client unavailable."
    ticker = args[0].upper()
    try:
        px = client.quote(ticker)
    except Exception as e:
        return f"❌ {e}"
    if px is None:
        return f"No quote for {ticker}."
    return f"{ticker}: ${px:.2f}"


def _cmd_pause(args, _client) -> str:
    reason = " ".join(args) if args else "manual via Telegram"
    PAUSE_FLAG.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FLAG.write_text(json.dumps({
        "ts": time.time(),
        "reason": reason,
    }))
    return f"🚫 Track A paused. Reason: {reason}\nResume with /resume."


def _cmd_resume(args, _client) -> str:
    if not PAUSE_FLAG.exists():
        return "Track A already active."
    PAUSE_FLAG.unlink()
    return "✅ Track A resumed."


def _cmd_watch(args, _client) -> str:
    if len(args) < 2:
        return "Usage: /watch TICKER PRICE\nExample: /watch NVDA 220"
    ticker = args[0].upper()
    try:
        price = float(args[1])
    except ValueError:
        return f"Bad price: {args[1]}"
    path = CONFIG / "watchlist_webull.yaml"
    wl = yaml.safe_load(path.read_text())
    entries = wl.setdefault("dip_buy", []) or []
    if any(e.get("ticker") == ticker for e in entries):
        return f"{ticker} already on dip_buy list."
    entries.append({"ticker": ticker, "trigger": price,
                     "thesis": "added via Telegram"})
    wl["dip_buy"] = entries
    path.write_text(yaml.safe_dump(wl, sort_keys=False))
    return (f"📝 Added {ticker} dip_buy @ ${price:.2f} to Webull list.\n"
            f"Monitor will pick up on next restart.")


def _cmd_supervisor(args, _client) -> str:
    p = LOGS / "supervisor.jsonl"
    if not p.exists():
        return "No supervisor cycles yet."
    try:
        last = p.read_text(encoding="utf-8").strip().split("\n")[-1]
        obj = json.loads(last)
    except Exception:
        return "Supervisor log unreadable."
    when = datetime.fromtimestamp(obj["ts"]).strftime("%H:%M:%S")
    parsed = obj.get("parsed", {})
    out = [f"Last supervisor cycle [{when}]:",
            parsed.get("summary", "?")]
    actions = parsed.get("actions", [])
    if actions:
        out.append("Actions:")
        for a in actions:
            out.append(f"  {a.get('type')}: {str(a)[:120]}")
    return "\n".join(out)


def _cmd_alerts(args, _client) -> str:
    p = LOGS / "alerts.jsonl"
    if not p.exists():
        return "No price alerts yet today."
    lines = p.read_text(encoding="utf-8").strip().split("\n")[-10:]
    out = ["Recent price alerts:"]
    for line in lines:
        if not line.strip():
            continue
        try:
            a = json.loads(line)
        except Exception:
            continue
        when = datetime.fromtimestamp(a["ts"]).strftime("%H:%M")
        out.append(f"  [{when}] {a.get('title', '?')[:140]}")
    return "\n".join(out)


def _cmd_log(args, _client) -> str:
    if len(args) < 4:
        return ("Usage: /log SIDE QTY TICKER PRICE [thesis...]\n"
                "Example: /log BUY 5 NVDA 220.50 earnings beat")
    side = args[0].upper()
    if side not in ("BUY", "SELL"):
        return f"Side must be BUY or SELL, got {side}"
    try:
        qty = int(args[1])
        ticker = args[2].upper()
        price = float(args[3])
    except ValueError as e:
        return f"Bad args: {e}"
    thesis = " ".join(args[4:]) if len(args) > 4 else ""

    import json as _json, time as _time, uuid as _uuid
    record = {
        "ts": _time.time(),
        "order_id": _uuid.uuid4().hex[:8],
        "track": "webull",
        "ticker": ticker,
        "side": side.lower(),
        "qty": qty,
        "qty_suggested": qty,
        "limit_price": price,
        "limit_suggested": price,
        "thesis": thesis,
        "kind": "manual",
        "executed_in": "webull_manual",
    }
    p = LOGS / "decisions.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(_json.dumps(record) + "\n")
    return (f"📝 Logged: {side} {qty} {ticker} @ {price}\n"
            f"id={record['order_id']}")


def _cmd_why(args, _client) -> str:
    """Decision trace — why trades did or didn't fire."""
    hours = 24.0
    if args:
        try:
            hours = float(str(args[0]).rstrip("hH"))
        except Exception:
            pass
    try:
        import decision_log
        return decision_log.summarize(hours)
    except Exception as e:
        return f"❌ /why err: {e}"


def _cmd_performance(args, _client) -> str:
    """Run live performance tracker, deliver summary to Telegram."""
    import subprocess
    venv_py = str(LOGS.parent / ".venv" / "Scripts" / "python.exe")
    script = str(LOGS.parent / "tools" / "performance.py")
    cmd = [venv_py, "-u", script, "--telegram"]
    if args:
        cmd.extend(["--since", args[0]])
    # Capture the detached run's output to a log so a failure isn't silent
    # (DEVNULL hid past failures -> user saw "dispatched" then nothing).
    try:
        out = open(str(LOGS / "daemon_logs" / "perf_dispatch.log"),
                   "a", encoding="utf-8")
    except Exception:
        out = subprocess.DEVNULL
    try:
        subprocess.Popen(cmd, cwd=str(LOGS.parent),
                          stdout=out, stderr=subprocess.STDOUT,
                          creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        return "📈 Performance report dispatched. Summary arrives shortly (~60-90s)."
    except Exception as e:
        return f"❌ /performance err: {e}"


def _cmd_analyze(args, _client) -> str:
    if not args:
        return "Usage: /analyze TICKER"
    ticker = args[0].upper()
    import subprocess
    venv_py = str(LOGS.parent / ".venv" / "Scripts" / "python.exe")
    script = str(LOGS.parent / "daemon" / "analyze_ticker.py")
    try:
        subprocess.Popen([venv_py, "-u", script, ticker, "--telegram"],
                          cwd=str(LOGS.parent),
                          stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        return (f"🧩 /analyze {ticker} dispatched (~2min, ~$0.50).\n"
                f"Verdict will arrive in this chat when ready.")
    except Exception as e:
        return f"❌ /analyze failed to spawn: {e}"


def _cmd_report(args, _client) -> str:
    """Trigger EOD report on demand. Returns short status message;
    actual report fires to Telegram via daemon/eod_report.py."""
    import subprocess
    cmd = [str(LOGS.parent / ".venv" / "Scripts" / "python.exe"),
            "-u", str(LOGS.parent / "daemon" / "eod_report.py"), "--now"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return f"EOD report failed: {r.stderr[:200]}"
        return "📊 EOD report triggered. Check Telegram in a few seconds."
    except FileNotFoundError:
        return "EOD report not yet built."
    except subprocess.TimeoutExpired:
        return "EOD report timed out."


_HANDLERS = {
    "help": _cmd_help,
    "status": _cmd_status,
    "positions": _cmd_positions,
    "trades": _cmd_trades,
    "news": _cmd_news,
    "quote": _cmd_quote,
    "pause": _cmd_pause,
    "resume": _cmd_resume,
    "watch": _cmd_watch,
    "log": _cmd_log,
    "supervisor": _cmd_supervisor,
    "alerts": _cmd_alerts,
    "report": _cmd_report,
    "analyze": _cmd_analyze,
    "performance": _cmd_performance,
    "perf": _cmd_performance,  # alias
    "why": _cmd_why,
}
