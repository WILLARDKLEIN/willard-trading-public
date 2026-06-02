"""Async fan-out aggregator — the core data layer.

gather_ticker(t) fans out across all enabled sources concurrently, merges +
dedups by url-hash id, applies the misattribution guard to search-based
sources, classifies each item with the live daemon's classifier, and returns
enriched results. Per-(source,ticker) TTL cache means a tight polling cycle
over many tickers stops re-spending upstream budget.

Reuses daemon/news.py (classify_material, headline_matches_ticker) verbatim —
same classification + security guard as the production scanners.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import analyst
from . import config
from . import noise
from .cache import TTLCache
from .models import NewsItem
from .sources import yahoo, googlenews, stocktwits, sec_edgar, finnhub_async

# Single coupling to live code. news.py is stdlib+requests only.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "daemon") not in sys.path:
    sys.path.insert(0, str(_ROOT / "daemon"))
from news import classify_material, headline_matches_ticker  # type: ignore  # noqa: E402

SOURCES = {
    "yahoo": yahoo,
    "google": googlenews,
    "stocktwits": stocktwits,
    "sec": sec_edgar,
    "finnhub": finnhub_async,
}


@dataclass
class Enriched:
    item: NewsItem
    material: bool
    category: str | None
    score: int

    def feed_record(self) -> dict:
        return self.item.feed_record(self.category, self.score)


def build_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=config.HTTP_TIMEOUT,
        headers={"User-Agent": config.USER_AGENT,
                 "Accept": "application/json, application/rss+xml, */*"},
        limits=httpx.Limits(max_connections=config.HTTP_MAX_CONNECTIONS),
        follow_redirects=True,
    )


def source_configured(name: str) -> bool:
    mod = SOURCES[name]
    fn = getattr(mod, "configured", None)
    return fn() if callable(fn) else True


async def _cached_fetch(name: str, ticker: str, client: httpx.AsyncClient,
                        cache: TTLCache) -> list[NewsItem]:
    key = (name, ticker.upper())
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        items = await SOURCES[name].fetch(ticker, client)
    except Exception as e:  # belt-and-suspenders; sources shouldn't raise
        print(f"[newsfeed] {name} {ticker} degraded: "
              f"{type(e).__name__}: {str(e)[:80]}", file=sys.stderr)
        items = []
    cache.set(key, items, config.TTL.get(name, 300))
    return items


async def gather_ticker(ticker: str, client: httpx.AsyncClient,
                        cache: TTLCache,
                        sources: list[str] | None = None) -> list[Enriched]:
    names = sources or config.ENABLED
    results = await asyncio.gather(
        *[_cached_fetch(n, ticker, client, cache) for n in names])

    merged: dict[int, NewsItem] = {}
    for name, items in zip(names, results):
        guard = name in config.ATTRIBUTION_GUARD_SOURCES
        for it in items:
            if guard and not headline_matches_ticker(it.headline, ticker.upper()):
                continue
            if it.id not in merged:   # dedup by url-hash; first source wins
                merged[it.id] = it

    out: list[Enriched] = []
    for it in merged.values():
        if it.source in config.SENTIMENT_ONLY_SOURCES:
            out.append(Enriched(it, False, None, 0))  # raw sentiment, not a catalyst
            continue
        material, cat, score = classify_material(it)
        # Demote 13F/holdings-churn spam the keyword classifier scores as M&A.
        if material and noise.is_noise(f"{it.headline} {it.summary}", it.url):
            material, cat, score = False, "noise", 0
        # Demote low-score analyst-rating events that don't name a brokerage.
        # Broader sources (Google News) surface opinion pieces using "Upgrade"
        # in the title without an analyst firm — would fire false positives.
        if material and analyst.requires_firm(cat, score) and \
                not analyst.has_firm_token(f"{it.headline} {it.summary}"):
            material, cat, score = False, "analyst_unverified", 0
        out.append(Enriched(it, material, cat, score))
    out = _dedup_stories(out)
    out.sort(key=lambda e: (e.score, e.item.datetime), reverse=True)
    return out


_FAR_FUTURE = 1 << 62


def _dedup_stories(items: list[Enriched]) -> list[Enriched]:
    """Collapse the same catalyst reported by multiple outlets.

    Material items sharing (ticker, category, calendar-day) are one story even
    when each outlet has a distinct URL (so url-hash dedup misses them). Among
    the duplicates, keep the highest-trust source (SEC/Yahoo over Google, which
    is the noisiest and most contamination-prone); break ties on earliest
    timestamp (first report = best entry timing). Without this, N outlets
    covering one upgrade would trigger N OTOCO orders.
    Non-material items pass through untouched.
    """
    from datetime import datetime, timezone
    kept: dict[tuple, Enriched] = {}
    passthrough: list[Enriched] = []

    def rank(e: Enriched) -> tuple:
        # Higher trust first, then earliest timestamp. Sort key: larger is
        # better, so negate ts to make earliest win under max().
        return (config.SOURCE_TRUST.get(e.item.source, 0),
                -(e.item.datetime or _FAR_FUTURE))

    for e in items:
        if not e.material:
            passthrough.append(e)
            continue
        if e.item.datetime:
            day = datetime.fromtimestamp(e.item.datetime, timezone.utc).date().isoformat()
        else:
            day = f"noid-{e.item.id}"   # no timestamp -> never collapse with others
        key = (e.item.ticker, e.category, day)
        cur = kept.get(key)
        if cur is None or rank(e) > rank(cur):
            kept[key] = e
    return passthrough + list(kept.values())


async def gather_universe(tickers: list[str], cache: TTLCache | None = None,
                          sources: list[str] | None = None,
                          concurrency: int | None = None
                          ) -> dict[str, list[Enriched]]:
    cache = cache or TTLCache()
    sem = asyncio.Semaphore(concurrency or config.UNIVERSE_CONCURRENCY)
    out: dict[str, list[Enriched]] = {}

    async with build_client() as client:
        async def one(t: str) -> None:
            async with sem:
                out[t.upper()] = await gather_ticker(t, client, cache, sources)
        await asyncio.gather(*[one(t) for t in tickers])
    return out
