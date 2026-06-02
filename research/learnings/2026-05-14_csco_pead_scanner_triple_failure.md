# csco_pead_scanner_triple_failure

_From strategist (escalated) on 2026-05-14._

CSCO 2026-05-14: PEAD scanner failed to evaluate via 3 simultaneous bugs: (1) cold-start seeds same-day events into seen — fix: only seed date < today-1; (2) gap uses close-to-close not open-vs-prior-close — fix: use Tradier quote today_open; (3) min_beat_pct=0.05 filters guidance-driven beats — dual trigger needed. Additionally: held-position filter vetoed auto-fire even if scanner had passed. Net: CSCO required full manual escalation. Fix all 3 bugs before NVDA earnings 2026-05-20.
