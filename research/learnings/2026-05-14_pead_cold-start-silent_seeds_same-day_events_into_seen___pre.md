# PEAD cold-start-silent seeds same-day events into seen — prevents evaluation

_From strategist (escalated) on 2026-05-14._

**Bug:** `cold_start_silent=True` adds ALL calendar events (including same-day / yesterday) to `seen` on first cycle without evaluating them. Those events can never fire. Fix: during cold start, only add events with `date < today - 1` to seen; leave recent events unkeyed so next cycle evaluates them properly.

**Secondary:** Gap measure (`bars[-1]['close']` vs `bars[-2]['close']`) uses close-to-close, not open-vs-prior-close as specified in pead.md. During 09:55 scan, today's bar may not reflect the gap-up open. Fix: use Tradier quote endpoint for today's open vs yesterday's close.

**Tertiary:** CSCO EPS beat was only 2.9%, below `min_beat_pct=0.05`. The +17% move was guidance-raise driven. Current scanner would filter CSCO even with seen cleared. Consider guidance-raise as separate signal modifier or lower `min_beat_pct` to 0.03 after backtest.
