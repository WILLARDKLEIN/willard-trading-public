"""Ticker -> company-name resolver, sourced from daemon/news.py TICKER_ALIASES.

Centralizes the single coupling to the live code so source modules stay
decoupled. If the daemon import fails (e.g. running fully standalone), we
degrade to the bare ticker — Google News still returns ticker-tagged results,
and the misattribution guard catches the noise downstream.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ALIASES: dict[str, set[str]] = {}


def _load() -> None:
    global _ALIASES
    if _ALIASES:
        return
    try:
        root = Path(__file__).resolve().parent.parent
        daemon = str(root / "daemon")
        if daemon not in sys.path:
            sys.path.insert(0, daemon)
        from news import TICKER_ALIASES  # type: ignore
        _ALIASES = TICKER_ALIASES
    except Exception:
        _ALIASES = {}


def company_query(ticker: str) -> str:
    """Best search string for Google News. Prefers a multi-word company name
    (most specific), else any alias, else the bare ticker."""
    _load()
    aliases = _ALIASES.get(ticker.upper())
    if not aliases:
        return ticker.upper()
    multi = [a for a in aliases if " " in a]
    name = max(multi, key=len) if multi else max(aliases, key=len)
    return name
