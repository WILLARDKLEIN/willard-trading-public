"""Unified news item + helpers shared across sources.

NewsItem is intentionally shape-compatible with daemon/news.py's classifier:
it exposes `.headline` and `.summary` so `classify_material(item)` works
unchanged. Cross-source dedup keys on `id`, a stable integer derived from
the article URL — so two sources reporting the same URL collapse to one,
and the int id slots into the existing int-keyed `.seen` dedup that the
live scanners already use.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def url_id(url: str) -> int:
    """Stable positive 60-bit int from a URL. Deterministic across runs."""
    h = hashlib.sha1(url.encode("utf-8", "replace")).hexdigest()
    return int(h[:15], 16)


def strip_html(text: str) -> str:
    """Remove tags + collapse whitespace. Defanging untrusted feed HTML."""
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    text = (text.replace("&amp;", "&").replace("&lt;", "<")
                .replace("&gt;", ">").replace("&quot;", '"')
                .replace("&#39;", "'").replace("&nbsp;", " "))
    return _WS_RE.sub(" ", text).strip()


def parse_rfc822(s: str) -> int:
    """RFC-822 date (RSS pubDate) -> unix seconds. 0 on failure."""
    if not s:
        return 0
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return 0


def parse_iso(s: str) -> int:
    """ISO-8601 (StockTwits created_at, SEC filingDate) -> unix seconds."""
    if not s:
        return 0
    try:
        s = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        # date-only "YYYY-MM-DD"
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            return 0


@dataclass
class NewsItem:
    ticker: str          # the QUERY ticker (validated), never the source's label
    headline: str
    summary: str
    source: str          # "yahoo" | "google" | "stocktwits" | "sec" | "finnhub"
    url: str
    datetime: int        # unix seconds
    id: int = 0          # url-hash; set in __post_init__ if 0

    def __post_init__(self) -> None:
        self.headline = strip_html(self.headline)[:500]
        self.summary = strip_html(self.summary)[:1000]
        if not self.id:
            self.id = url_id(self.url or f"{self.source}:{self.headline}")

    def feed_record(self, category: str | None, score: int) -> dict:
        """Emit the exact news_feed.jsonl schema the live scanners expect."""
        import time as _t
        return {
            "ts": _t.time(),
            "ticker": self.ticker,
            "headline": self.headline,
            "summary": self.summary,
            "source": self.source,
            "url": self.url,
            "datetime": self.datetime,
            "id": self.id,
            "category": category,
            "score": score,
        }

    def as_dict(self) -> dict:
        return asdict(self)
