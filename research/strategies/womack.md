# Womack — Analyst Revision Drift

**Source:** Womack (1996); Loh & Stulz NBER 14971.
**Status:** LIVE — `daemon/scanner_womack.py`, `config/strategy_womack.yaml`.

## Edge
Stocks upgraded by analysts drift +2.4% over following month. Effect concentrated days 1-14. We trade first 5 days.

## Signal source
Finnhub `/stock/recommendation` (free, monthly aggregated buckets per ticker: strongBuy, buy, hold, sell, strongSell). `/stock/price-target` is paid (403 on free) — NOT wired.

## Trigger
Month-over-month bullish_total (buy + strongBuy) increases by >= `min_upgrades_delta` (default 1). Score = delta count.

## Filters
- price > 20D SMA (uptrend regime)
- ATR(14) > 0
- not already held
- governor approves
- price in [$5, $2000] (no penny / no Berkshire-class)

## Bracket
- entry: limit @ price × 1.002
- stop: entry − 1.5 × ATR(14)
- take: entry + 2.0 × ATR(14)
- duration: day (OCO legs)
- notional: 10% of equity

## Why this strategy
- Event-driven, sparse fires → PDT-safe
- Finnhub endpoints purpose-built
- Orthogonal to Willard's manual chart-based picks
- Robust across decades in literature

## Caveats
- Monthly granularity loses event-level signal (paid `/upgrade-downgrade` would fix)
- Consensus aggregation loses analyst-quality differentiation
- Effect strongest first 48h — monthly data may miss the window
- News-event scanner ([news_event.md](news_event.md)) is the faster companion

## Tuning levers (config/strategy_womack.yaml)
- `min_upgrades_delta` — raise to 2+ if too noisy
- `score_threshold` — raise to filter low-conviction
- `stop_atr_mult` / `take_atr_mult` — adjust R:R
- `target_position_pct` — size of slot

## Backtests
None yet. See [backtests/](../backtests/).
