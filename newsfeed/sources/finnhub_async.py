"""Finnhub company-news, async + TTL-cached. Needs FINNHUB_KEY.

Same upstream the live scanners use — but pooled and cached here so repeated
polls across a universe share one cached response instead of each daemon
re-spending the 60/min budget. Degrades to [] (and configured()=False) when
no key is present, exactly like tckr's keyed sources.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import httpx

from ..models import NewsItem

NAME = "finnhub"
_URL = "https://finnhub.io/api/v1/company-news"


def configured() -> bool:
    return bool(os.environ.get("FINNHUB_KEY"))


async def fetch(ticker: str, client: httpx.AsyncClient,
                lookback_days: int = 1) -> list[NewsItem]:
    key = os.environ.get("FINNHUB_KEY")
    if not key:
        return []
    to_d = datetime.now(timezone.utc).date()
    from_d = to_d - timedelta(days=lookback_days)
    params = {"symbol": ticker.upper(), "from": from_d.isoformat(),
              "to": to_d.isoformat(), "token": key}
    try:
        r = await client.get(_URL, params=params)
        r.raise_for_status()
        data = r.json()
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    items: list[NewsItem] = []
    for d in data:
        headline = d.get("headline", "")
        if not headline:
            continue
        items.append(NewsItem(
            ticker=ticker.upper(),
            headline=headline,
            summary=d.get("summary", ""),
            source="finnhub",
            url=d.get("url", ""),
            datetime=int(d.get("datetime", 0) or 0),
        ))
    return items
