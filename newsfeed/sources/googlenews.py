"""Google News search RSS by company name. Keyless, broad, noisy.

Coverage is wide but cross-company contamination is real, so the aggregator's
headline_matches_ticker guard is load-bearing for this source specifically.
"""
from __future__ import annotations

from urllib.parse import quote_plus

import httpx

from ..models import NewsItem, parse_rfc822
from ..names import company_query
from .base import parse_rss_items

NAME = "google"
_BASE = "https://news.google.com/rss/search"


async def fetch(ticker: str, client: httpx.AsyncClient) -> list[NewsItem]:
    name = company_query(ticker)
    q = quote_plus(f'"{name}" stock')
    url = f"{_BASE}?q={q}&hl=en-US&gl=US&ceid=US:en"
    try:
        r = await client.get(url)
        r.raise_for_status()
    except Exception:
        return []
    items: list[NewsItem] = []
    for it in parse_rss_items(r.text):
        title = it["title"]
        if not title:
            continue
        # Google News titles are "Headline - Publisher". Split off publisher.
        publisher = it["source"]
        if not publisher and " - " in title:
            title, _, publisher = title.rpartition(" - ")
        items.append(NewsItem(
            ticker=ticker.upper(),
            headline=title,
            summary=publisher,
            source="google",
            url=it["link"],
            datetime=parse_rfc822(it["pubDate"]),
        ))
    return items
