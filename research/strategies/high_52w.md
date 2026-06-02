# 52-Week High Breakout (George-Hwang)

**Source:** George & Hwang, *J. Finance* 2004.
**Status:** DEFERRED. Research recommended but not yet built.

## Edge
Anchoring bias → underreaction when stocks break 52-week high. Continuation persists. Yields ~0.65%/month historical. Persistent across 18/20 international markets.

## Why deferred
- Overlaps conceptually with Willard's manual breakout-style swings (correlation risk with Webull book)
- Requires 252-day rolling price cache per ticker (~125KB × 500 = 62MB state file or per-ticker JSON)
- Less event-driven, more state-management

## Trigger (if built)
- new 252-day intraday high today AND
- close in top 20% of day's range AND
- volume > 1.5 × 20D avg

## Filters
- price > 50D SMA
- ATR(14) > 0
- not already held

## Bracket
- entry: limit @ close × 1.002 (or market-on-close)
- stop: entry − 2.0 × ATR (wider for breakout)
- take: +3.0 × ATR trailing or 5-day max
- notional: 10% of equity

## Caveats
- Momentum-crash risk on regime turns
- Breakouts fail ~50%; bracket sizing critical
- May want to skip during high VIX regimes

## Build effort estimate
~3 hours: history cache + breakout scanner + tests.

## Triggers to revisit
- Once Womack + PEAD validated 2+ weeks
- Or if Womack proves too sparse and we need more signal volume
