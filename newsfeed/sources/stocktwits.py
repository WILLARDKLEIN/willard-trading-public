"""StockTwits per-symbol social stream. Keyless but frequently rate-limited.

High noise (social chatter, not editorial). Included for sentiment coverage;
the classifier + score floor downstream filter most of it out. 429/403 from
cloud IPs is common and expected -> graceful [] return.
"""
from __future__ import annotations

import httpx

from ..models import NewsItem, parse_iso

NAME = "stocktwits"
_URL = "https://api.stocktwits.com/api/2/streams/symbol/{sym}.json"
_MAX = 15  # cap messages per symbol; the stream is long and noisy


async def fetch(ticker: str, client: httpx.AsyncClient) -> list[NewsItem]:
    try:
        r = await client.get(_URL.format(sym=ticker.upper()))
        r.raise_for_status()
        data = r.json()
    except Exception:
        return []
    msgs = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(msgs, list):
        return []
    items: list[NewsItem] = []
    for m in msgs[:_MAX]:
        body = (m.get("body") or "").strip()
        if not body:
            continue
        mid = m.get("id")
        url = f"https://stocktwits.com/message/{mid}" if mid else \
              f"https://stocktwits.com/symbol/{ticker.upper()}"
        items.append(NewsItem(
            ticker=ticker.upper(),
            headline=body,
            summary="",
            source="stocktwits",
            url=url,
            datetime=parse_iso(m.get("created_at", "")),
        ))
    return items
