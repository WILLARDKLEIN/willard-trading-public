# pead_eps_beat_threshold_too_tight

_From strategist (escalated) on 2026-05-14._

CSCO Q3 2026: EPS beat 2.9%, guidance raised materially, stock +12-17%. PEAD scanner filtered it out (min_beat_pct=0.05). Gap criterion easily met. Suggests min_beat_pct=0.05 misses guidance-driven beats where market rewards forward revision, not just EPS delta. Consider dual trigger: (EPS beat >= 5%) OR (EPS beat >= 2% AND guidance raised). Needs backtest before tuning.
