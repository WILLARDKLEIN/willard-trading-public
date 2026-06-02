"""Telegram bot — alerts with inline APPROVE/REJECT buttons.

Bot architecture:
- send_alert() posts message with inline keyboard. Used by monitor.py on trigger.
- callback_loop() long-polls getUpdates for button taps. Run in its own thread
  or process. On tap, fires submit_pending() or reject_pending() via executor.
- edit_message() updates the original alert to show outcome.

Setup: see docs/telegram_setup.md. Required env vars:
    TELEGRAM_TOKEN     — from @BotFather
    TELEGRAM_CHAT_ID   — your chat id (numeric). Allowlist for callbacks.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

TG_BASE = "https://api.telegram.org"


@dataclass
class TelegramConfig:
    token: str
    chat_id: str

    @classmethod
    def from_env(cls) -> "TelegramConfig":
        tok = os.environ.get("TELEGRAM_TOKEN", "")
        chat = os.environ.get("TELEGRAM_CHAT_ID", "")
        if not tok or not chat:
            raise RuntimeError("TELEGRAM_TOKEN / TELEGRAM_CHAT_ID missing")
        return cls(token=tok, chat_id=chat)


class TelegramBot:
    def __init__(self, cfg: TelegramConfig | None = None):
        self.cfg = cfg or TelegramConfig.from_env()
        self.session = requests.Session()

    def _api(self, method: str, **payload) -> dict:
        url = f"{TG_BASE}/bot{self.cfg.token}/{method}"
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                r = self.session.post(url, json=payload, timeout=30)
                if r.status_code >= 500:
                    last_err = requests.exceptions.HTTPError(
                        f"{r.status_code} server error")
                    time.sleep(2 ** attempt)
                    continue
                r.raise_for_status()
                return r.json()
            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout) as e:
                # Transient (DNS hiccup, RemoteDisconnected) — back off + retry
                last_err = e
                time.sleep(2 ** attempt)
                continue
            except requests.exceptions.HTTPError:
                # 4xx (bad markdown etc.) — don't retry; let caller fall back
                raise
        raise last_err if last_err else RuntimeError("telegram _api failed")

    def send_alert(self, *, order_id: str, title: str, body: str,
                    actions: list[tuple[str, str]] | None = None) -> int | None:
        """Send a message with inline buttons.

        actions: list of (button_label, callback_data) tuples.
        Returns message_id, or None on failure.
        """
        if actions is None:
            actions = [
                ("✅ APPROVE", f"approve_{order_id}"),
                ("❌ REJECT", f"reject_{order_id}"),
                ("📊 ANALYZE", f"analyze_{order_id}"),
            ]
        keyboard = {
            "inline_keyboard": [[
                {"text": label, "callback_data": data}
                for label, data in actions
            ]],
        }
        text = f"*{title}*\n\n{body}"
        try:
            resp = self._api("sendMessage",
                              chat_id=self.cfg.chat_id,
                              text=text,
                              parse_mode="Markdown",
                              reply_markup=keyboard)
            if resp.get("ok"):
                return resp["result"]["message_id"]
        except Exception as e:
            print(f"[TELEGRAM SEND ERR] {e}")
        return None

    def send_text(self, text: str, *, markdown: bool = True) -> None:
        # Telegram caps a single sendMessage at 4096 chars. EOD reports and
        # /perf output blow past this; split on newline boundaries so the
        # message survives as 2+ messages instead of a 400 Bad Request.
        MAX_CHUNK = 4000
        if len(text) <= MAX_CHUNK:
            chunks = [text]
        else:
            chunks: list[str] = []
            buf = ""
            for line in text.split("\n"):
                line_nl = line + "\n"
                if len(line_nl) > MAX_CHUNK:
                    if buf:
                        chunks.append(buf)
                        buf = ""
                    for i in range(0, len(line_nl), MAX_CHUNK):
                        chunks.append(line_nl[i:i + MAX_CHUNK])
                    continue
                if len(buf) + len(line_nl) > MAX_CHUNK:
                    chunks.append(buf)
                    buf = line_nl
                else:
                    buf += line_nl
            if buf:
                chunks.append(buf)
        for chunk in chunks:
            payload = {"chat_id": self.cfg.chat_id, "text": chunk}
            if markdown:
                payload["parse_mode"] = "Markdown"
            try:
                self._api("sendMessage", **payload)
            except Exception as e:
                if markdown:
                    try:
                        self._api("sendMessage",
                                  chat_id=self.cfg.chat_id, text=chunk)
                        continue
                    except Exception:
                        pass
                print(f"[TELEGRAM TEXT ERR] {e}")

    def send_suggestion(self, *, order_id: str, title: str, body: str) -> int | None:
        """Track B (Webull) — info card with LOGGED + SKIPPED buttons only.

        Tap LOGGED after you execute in Webull. SKIPPED journals you ignored it.
        No auto-execute happens — daemon doesn't touch Webull.
        """
        actions = [
            ("📝 LOGGED", f"logged_{order_id}"),
            ("⏭ SKIPPED", f"skipped_{order_id}"),
        ]
        return self.send_alert(order_id=order_id, title=title, body=body,
                                actions=actions)

    def send_tradier_executed(self, *, order_id: str, title: str,
                                body: str) -> int | None:
        """Track A confirmation — FYI message after autonomous Tradier fill."""
        try:
            resp = self._api("sendMessage",
                              chat_id=self.cfg.chat_id,
                              text=f"*{title}*\n\n{body}",
                              parse_mode="Markdown")
            if resp.get("ok"):
                return resp["result"]["message_id"]
        except Exception as e:
            print(f"[TELEGRAM EXECUTED ERR] {e}")
        return None

    def edit_message(self, message_id: int, new_text: str) -> None:
        try:
            self._api("editMessageText",
                      chat_id=self.cfg.chat_id,
                      message_id=message_id,
                      text=new_text,
                      parse_mode="Markdown")
        except Exception as e:
            print(f"[TELEGRAM EDIT ERR] {e}")

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            self._api("answerCallbackQuery",
                      callback_query_id=callback_id,
                      text=text)
        except Exception as e:
            print(f"[TELEGRAM CB ERR] {e}")

    def get_updates(self, offset: int | None = None, timeout: int = 25,
                     allowed_updates: list[str] | None = None) -> list:
        url = f"{TG_BASE}/bot{self.cfg.token}/getUpdates"
        allowed = allowed_updates if allowed_updates is not None else ["message", "callback_query"]
        params = {"timeout": timeout, "allowed_updates": json.dumps(allowed)}
        if offset is not None:
            params["offset"] = offset
        try:
            r = self.session.get(url, params=params, timeout=timeout + 5)
            r.raise_for_status()
            data = r.json()
            return data.get("result", []) if data.get("ok") else []
        except requests.exceptions.Timeout:
            return []
        except Exception as e:
            print(f"[TELEGRAM POLL ERR] {e}")
            time.sleep(2)
            return []

    def reply_to(self, message_id: int, text: str,
                  markdown: bool = False) -> None:
        """Reply to a specific message (threaded). Falls back to plain text."""
        payload = {"chat_id": self.cfg.chat_id, "text": text,
                    "reply_to_message_id": message_id}
        if markdown:
            payload["parse_mode"] = "Markdown"
        try:
            self._api("sendMessage", **payload)
        except Exception as e:
            if markdown:
                try:
                    payload.pop("parse_mode", None)
                    self._api("sendMessage", **payload)
                    return
                except Exception:
                    pass
            print(f"[TELEGRAM REPLY ERR] {e}")


CallbackHandler = Callable[[str, str, str], str]
MessageHandler = Callable[[str, int], str]


def callback_loop(bot: TelegramBot, handler: CallbackHandler,
                  state_path: Path,
                  message_handler: MessageHandler | None = None) -> None:
    """Long-poll updates. Dispatches callback_query + message events.

    handler(action, order_id, message_text) -> reply_text  (for buttons)
    message_handler(text, message_id) -> reply_text         (for free text)
    """
    offset = _load_offset(state_path)
    allowed = ["callback_query"]
    if message_handler is not None:
        allowed.append("message")
    print(f"[TG] update loop started, offset={offset}, allowed={allowed}")
    while True:
        updates = bot.get_updates(offset=offset, timeout=25,
                                    allowed_updates=allowed)
        for upd in updates:
            offset = upd["update_id"] + 1

            cq = upd.get("callback_query")
            if cq:
                _dispatch_callback(bot, cq, handler)
                continue

            msg = upd.get("message")
            if msg and message_handler is not None:
                _dispatch_message(bot, msg, message_handler)
                continue

        _save_offset(state_path, offset)


def _dispatch_callback(bot: TelegramBot, cq: dict,
                        handler: CallbackHandler) -> None:
    from_chat = str(cq.get("message", {}).get("chat", {}).get("id", ""))
    if from_chat != bot.cfg.chat_id:
        bot.answer_callback(cq["id"], "Not authorized.")
        return
    data = cq.get("data", "")
    if "_" not in data:
        bot.answer_callback(cq["id"], "Bad callback.")
        return
    action, order_id = data.split("_", 1)
    message_id = cq.get("message", {}).get("message_id")
    original_text = cq.get("message", {}).get("text", "")
    try:
        reply = handler(action, order_id, original_text)
    except Exception as e:
        reply = f"Handler error: {e}"
    bot.answer_callback(cq["id"], reply[:200])
    if message_id:
        bot.edit_message(message_id, f"{original_text}\n\n— {reply}")


def _dispatch_message(bot: TelegramBot, msg: dict,
                        message_handler: MessageHandler) -> None:
    from_chat = str(msg.get("chat", {}).get("id", ""))
    if from_chat != bot.cfg.chat_id:
        return
    text = msg.get("text", "")
    message_id = msg.get("message_id", 0)
    if not text:
        return
    try:
        reply = message_handler(text, message_id)
    except Exception as e:
        reply = f"Handler error: {e}"
    if reply and message_id:
        bot.reply_to(message_id, reply)


def _load_offset(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        return int(path.read_text().strip())
    except Exception:
        return None


def _save_offset(path: Path, offset: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(offset))
