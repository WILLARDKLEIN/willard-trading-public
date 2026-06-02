"""Yahoo Finance per-ticker headlines RSS. Keyless, no rate limit."""
from __future__ import annotations

import httpx

from ..models import NewsItem, parse_rfc822
from .base import parse_rss_items

NAME = "yahoo"
_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline"


async def fetch(ticker: str, client: httpx.AsyncClient) -> list[NewsItem]:
    params = {"s": ticker, "region": "US", "lang": "en-US"}
    try:
        r = await client.get(_URL, params=params)
        r.raise_for_status()
    except Exception:
        return []
    items: list[NewsItem] = []
    for it in parse_rss_items(r.text):
        if not it["title"]:
            continue
        items.append(NewsItem(
            ticker=ticker.upper(),
            headline=it["title"],
            summary=it["description"],
            source="yahoo",
            url=it["link"],
            datetime=parse_rfc822(it["pubDate"]),
        ))
    return items
