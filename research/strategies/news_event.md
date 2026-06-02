# News-Event Upgrade Trigger

**Source:** Womack (1996) variant; Loh & Stulz NBER 14971 first-48h effect.
**Status:** LIVE — `daemon/scanner_news_event.py`.

## Edge
Finnhub monthly aggregated recommendations LAG the actual upgrade event. News scanner already catches individual upgrade headlines in real-time. Trade those directly — captures the first-48h drift Womack misses.

## Signal source
`logs/news_feed.jsonl` (written by `daemon/news_scanner.py`). Looks for entries where:
- `category` in `{upgrade, analyst_pt_change}`
- `score` >= 5
- `datetime` within last `max_event_age_seconds` (default 7200 = 2 hrs)
- ticker in S&P 500 universe (broader pool than Webull-only)
- not already held

## Filters
Same as Womack: price > 20D SMA, ATR available, governor approves, $5 < price < $2000.

## Bracket
- entry: limit @ price × 1.002
- stop: entry − 1.5 × ATR(14)
- take: entry + 2.0 × ATR(14)
- notional: 10% of equity

## Why separate from Womack scanner
- Reuses existing news_feed.jsonl — no extra Finnhub calls
- Reacts in seconds, not 45-min cycles
- Multiple upgrades per day possible, governor caps prevent overtrading
- Different signal class (event-discrete) vs Womack (monthly aggregate)

## Caveats
- News scanner classifier is regex-based — false positives possible
- Penny-stock spam in some Finnhub feeds — price filter critical
- Headline can come AFTER market move, chasing risk — governor's `max_chase_pct` helps

## Tuning
- `min_score` (5 default) — raise to filter regex noise
- `max_event_age_seconds` (7200 default) — shorter = fresher signal, fewer fires
