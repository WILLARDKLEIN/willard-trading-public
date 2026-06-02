"""Price-derived indicators: SMA, ATR. Backed by Tradier historical bars.

Tradier /markets/history endpoint returns OHLC. Free in sandbox.
We pull daily bars and compute locally.

Cache 1-hour TTL per (ticker, period) to keep API budget sane.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests


@dataclass
class _CacheEntry:
    bars: list[dict]
    fetched_at: float


_CACHE: dict[tuple[str, str], _CacheEntry] = {}
_CACHE_TTL_SECONDS = 3600


def _history(client, ticker: str, days: int = 60) -> list[dict]:
    """Fetch daily OHLC bars from Tradier. Returns list of dicts."""
    cache_key = (ticker, f"d{days}")
    cached = _CACHE.get(cache_key)
    if cached and (time.time() - cached.fetched_at) < _CACHE_TTL_SECONDS:
        return cached.bars

    from datetime import date, timedelta
    end_d = date.today()
    start_d = end_d - timedelta(days=days * 2)  # weekends/holidays buffer

    url = f"{client.cfg.base}/markets/history"
    params = {
        "symbol": ticker,
        "interval": "daily",
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
    }
    try:
        r = client.session.get(url, params=params, timeout=10)
        r.raise_for_status()
        data = r.json()
    except requests.exceptions.RequestException:
        return []
    history = data.get("history")
    if not history or history == "null":
        return []
    day = history.get("day", [])
    if isinstance(day, dict):
        day = [day]
    _CACHE[cache_key] = _CacheEntry(bars=day, fetched_at=time.time())
    return day


def sma(client, ticker: str, period: int = 20) -> float | None:
    bars = _history(client, ticker, days=period * 2)
    if len(bars) < period:
        return None
    closes = [float(b["close"]) for b in bars[-period:]]
    return sum(closes) / period


def atr(client, ticker: str, period: int = 14) -> float | None:
    """Average True Range over `period` daily bars."""
    bars = _history(client, ticker, days=period * 3)
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        prev_c = float(bars[i - 1]["close"])
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def last_close(client, ticker: str) -> float | None:
    bars = _history(client, ticker, days=5)
    if not bars:
        return None
    return float(bars[-1]["close"])
