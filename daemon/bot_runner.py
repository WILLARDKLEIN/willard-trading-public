"""Telegram update handler — buttons + slash commands + LLM fallback.

Dispatch:
    callback_query (button tap)  -> handle_callback
    message starting with "/"    -> telegram_commands.execute
    message plain text           -> telegram_llm.answer (claude CLI)

Allowlist: chat_id check inside callback_loop. Only Willard's chat works.

Run: .venv\\Scripts\\python.exe daemon\\bot_runner.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from executor import (find_pending, find_suggestion, mark_logged, mark_skipped,  # noqa: E402
                       reject_pending, submit_pending)
from telegram_bot import TelegramBot, callback_loop  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402
import telegram_commands  # noqa: E402
import telegram_llm  # noqa: E402

LOGS = ROOT / "logs"
OFFSET_PATH = LOGS / ".tg_offset"

_tradier_client: Tradier | None = None


def _get_tradier() -> Tradier | None:
    global _tradier_client
    if _tradier_client is not None:
        return _tradier_client
    try:
        cfg = TradierConfig.from_env()
        _tradier_client = Tradier(cfg)
        return _tradier_client
    except Exception as e:
        print(f"[BOT] Tradier client init failed: {e}")
        return None


def handle_callback(action: str, order_id: str, original_text: str) -> str:
    if action == "logged":
        record = find_suggestion(LOGS, order_id)
        if not record:
            return f"Suggestion {order_id} not found."
        result = mark_logged(LOGS, order_id)
        if result["ok"]:
            r = result["record"]
            return f"📝 Logged {r['ticker']} {r['side']} {r['qty']} @ {r['limit_price']:.2f}"
        return f"❌ Log failed: {result['message']}"

    if action == "skipped":
        result = mark_skipped(LOGS, order_id)
        if result["ok"]:
            r = result["record"]
            return f"⏭ Skipped {r['ticker']} {r['kind']}"
        return f"❌ {result['message']}"

    if action == "analyze":
        record = find_suggestion(LOGS, order_id) or find_pending(LOGS, order_id)
        if not record:
            return f"Order {order_id} not found."
        return (f"📊 Open Claude Code, run analyze prompt on "
                f"`{record['ticker']}` — see claude/analyze_alert.md")

    if action == "reject":
        result = reject_pending(LOGS, order_id)
        return result["message"]

    if action == "approve":
        record = find_pending(LOGS, order_id)
        if not record:
            return f"Order {order_id} not in pending."
        client = _get_tradier()
        if client is None:
            return "Tradier not configured."
        if not client.cfg.is_sandbox:
            return ("⚠️ Production env — refuse from Telegram. "
                    "Use approve.py CLI with double-confirm.")
        result = submit_pending(LOGS, order_id, client)
        if result["ok"]:
            r = result["record"]
            return (f"✅ Submitted to SANDBOX: {r['side']} {r['qty']} "
                    f"{r['ticker']} @ {r['limit_price']:.2f}")
        return f"❌ Submit failed: {result['message']}"

    return f"Unknown action: {action}"


def handle_message(text: str, message_id: int) -> str:
    """Inbound free-text → slash dispatch or LLM fallback."""
    text = text.strip()
    if not text:
        return ""

    if text.startswith("/"):
        name, args = telegram_commands.parse_command(text)
        if not name:
            return "Bad command."
        client = _get_tradier()
        reply = telegram_commands.execute(name, args, client)
        print(f"[CMD] /{name} {args} -> {reply[:80]}")
        return reply

    print(f"[MSG] free-text → LLM: {text[:80]}")
    reply = telegram_llm.answer(text)
    print(f"[MSG] LLM reply ({len(reply)} chars)")
    return reply


def main() -> int:
    bot = TelegramBot()
    print(f"[BOT] starting update loop, chat_id={bot.cfg.chat_id}")
    bot.send_text("🤖 Bot online — commands + free-text both wired. Try /help.",
                   markdown=False)
    callback_loop(bot, handle_callback, OFFSET_PATH,
                   message_handler=handle_message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
