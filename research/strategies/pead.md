# PEAD — Post-Earnings Announcement Drift

**Source:** Bernard & Thomas (1989); Lan et al. SSRN 2024.
**Status:** LIVE — `daemon/scanner_pead.py`, `config/strategy_pead.yaml`.

## Edge
Stocks with large earnings surprises drift in direction of surprise for days to weeks. Capture early-window 3-5 days.

## Signal source
Finnhub `/calendar/earnings` (free) — daily list of reporting companies + actual + estimate.

## Trigger
Day after earnings release:
- reported EPS beats consensus by >= `min_beat_pct` (default 5%)
- open-day return (today open vs yesterday close) >= `min_gap_pct` (default 2%)
- entry at open + 30 min (avoid open volatility, ride continuation)

## Filters
- price > 20D SMA (uptrend regime)
- ATR(14) > 0
- not already held
- governor approves
- daily volume > 500K (liquidity floor)
- market cap > $1B (avoid micro-caps, effect strongest large-cap)

## Bracket
- entry: limit @ price × 1.002
- stop: entry − 1.5 × ATR(14)
- take: entry + 3.0 × ATR(14)  (wider take vs Womack)
- duration: day → reset GTC next day if needed
- notional: 10% of equity

## Caveats
- Effect has decayed materially since 2000s (Columbia paper)
- Earnings-day gaps can skip OTOCO stops — wider stop needed
- Filter out tickers with imminent dividend ex-dates (price-gap noise)

## Tuning
- `min_beat_pct` (0.05 default) — raise to 0.10 for higher-conviction setups
- `min_gap_pct` (0.02 default) — confirmation that market is rewarding surprise
- `take_atr_mult` (3.0 default) — drift goes longer than Womack reversion

## Backtests
None yet.
