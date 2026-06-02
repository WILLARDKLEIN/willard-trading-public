"""Source registry, TTLs, endpoints, HTTP defaults.

TTL per source mirrors tckr's "TTL-cached per source": cheap/static feeds
get long TTLs, fast-moving ones short. Cache cuts redundant upstream calls
when many tickers are polled on a tight cycle — the whole point of this fork
(stop hammering Finnhub's 60/min ceiling).
"""
from __future__ import annotations

# Contact UA — SEC EDGAR REQUIRES a descriptive User-Agent with contact.
# (https://www.sec.gov/os/webmaster-faq#developers)
USER_AGENT = "willard-trading-newsfeed/0.1 (willardkstudio@gmail.com)"

HTTP_TIMEOUT = 15.0          # seconds per request
HTTP_MAX_CONNECTIONS = 20    # shared AsyncClient pool

# Per-source response TTL (seconds). Tuned to live ABOVE the shadow scanner's
# 10-min cycle so a cycle's just-set entries don't expire before the next
# cycle reads them (Stage B saw 0% hit rate at TTL=300 vs cycle=600). Cache
# value: when multiple callers share within the TTL window, only one hits
# upstream.
TTL = {
    "yahoo": 660,        # 11 min — survives one 10-min cycle + buffer
    "google": 660,       # 11 min
    "stocktwits": 180,   # 3 min — social moves fast; intentionally below cycle
    "sec": 1800,         # 30 min — filings are discrete, slow-changing events
    "finnhub": 660,      # 11 min — protects the 60/min budget
}

# Long TTL for the SEC ticker->CIK map (rarely changes).
SEC_TICKER_MAP_TTL = 86400  # 24 h

# Which sources are active by default (CLI/aggregator can override).
# stocktwits dropped: 2 shadow days returned 0 usable records (429/403 from
# cloud IPs, as its module docstring predicted) — pure fan-out latency/failure
# surface with no yield. Module + SENTIMENT_ONLY entry kept so re-enabling is a
# one-line change if egress ever changes.
ENABLED = ["yahoo", "google", "sec", "finnhub"]

# Per-source tier for `status` output (mirrors tckr's tier column).
TIER = {
    "yahoo": "keyless-free",
    "google": "keyless-free",
    "stocktwits": "keyless-free",
    "sec": "keyless-free",
    "finnhub": "keyed-free",   # needs FINNHUB_KEY
}

# Default bounded concurrency when scanning a whole universe.
UNIVERSE_CONCURRENCY = 8

# Sources whose headlines may be market-wide / cross-company and so need the
# daemon's headline_matches_ticker misattribution guard. Includes the editorial
# feeds: Google (name-search), Yahoo and Finnhub company-news both attach
# generic market commentary to a symbol (e.g. "International ETF" under NVDA),
# which is exactly why the live news_scanner.py guards Finnhub too.
# Left UNGUARDED: stocktwits (post explicitly $-tags the symbol = valid
# attribution) and sec (filings are CIK-authoritative).
ATTRIBUTION_GUARD_SOURCES = {"google", "yahoo", "finnhub"}

# Sentiment-only sources: kept as raw items but NEVER run through the catalyst
# classifier. Social chatter is not a market catalyst — scoring a StockTwits
# post as "acquisition/s9" is meaningless. These items stay available (raw
# sentiment) but are forced non-material so they never reach the catalyst feed.
SENTIMENT_ONLY_SOURCES = {"stocktwits"}

# Source trust ranking for cross-outlet story dedup. When the same catalyst
# (ticker, category, calendar-day) is reported by multiple sources, keep the
# highest-trust copy. SEC filings are CIK-authoritative; Google name-search is
# the noisiest/most contamination-prone (69% of feed volume in shadow). Higher
# = more trusted. Unknown sources default to 0.
SOURCE_TRUST = {
    "sec": 3,
    "yahoo": 2,
    "finnhub": 2,
    "google": 1,
    "stocktwits": 0,
}
