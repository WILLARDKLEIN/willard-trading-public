# governor_daily_reset_failure

_From strategist (close) on 2026-05-15._

governor_state.json showed `date: 2026-05-14` at close on 2026-05-15. Daily reset (trades_today → 0, retriggers_per_ticker → {}) did not run at session start. Tradier trades_today counter was stale — would have blocked valid trades under max_trades_per_day:5 prematurely.

**Fix needed:** Verify governor reset logic in monitor.py triggers on calendar date change, not just on daemon start.
