"""Pushover wrapper + alert dedup.

Pushover docs: https://pushover.net/api
Env vars required: PUSHOVER_USER, PUSHOVER_TOKEN
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import requests

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"


class Alerter:
    def __init__(self, log_path: Path, cooldown_seconds: int = 1800):
        self.log_path = log_path
        self.cooldown = cooldown_seconds
        self.last_fired: dict[str, float] = {}
        self.user = os.environ.get("PUSHOVER_USER")
        self.token = os.environ.get("PUSHOVER_TOKEN")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def _key(self, ticker: str, kind: str) -> str:
        return f"{ticker}:{kind}"

    def should_fire(self, ticker: str, kind: str) -> bool:
        k = self._key(ticker, kind)
        now = time.time()
        last = self.last_fired.get(k, 0)
        return (now - last) >= self.cooldown

    def fire(self, ticker: str, kind: str, title: str, message: str,
             priority: int = 0) -> None:
        if not self.should_fire(ticker, kind):
            return
        record = {
            "ts": time.time(),
            "ticker": ticker,
            "kind": kind,
            "title": title,
            "message": message,
            "priority": priority,
        }
        self._send(title, message, priority)
        self.last_fired[self._key(ticker, kind)] = time.time()
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def _send(self, title: str, message: str, priority: int) -> None:
        if not self.user or not self.token:
            print(f"[PUSHOVER DRY-RUN] {title}: {message}")
            return
        payload = {
            "user": self.user,
            "token": self.token,
            "title": title,
            "message": message,
            "priority": priority,
        }
        try:
            r = requests.post(PUSHOVER_URL, data=payload, timeout=10)
            r.raise_for_status()
        except Exception as e:
            print(f"[PUSHOVER ERROR] {e}")
