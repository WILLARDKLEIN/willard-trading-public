# csco_pead_dual_trigger_thesis

_From strategist (escalated) on 2026-05-15._

CSCO Q3 2026: EPS beat 2.9% (below 5% threshold) but guidance raise + AI order surge drove +12-17% surge. PEAD scanner filtered out. Pattern: guidance-raise beats where EPS delta is modest but forward revision is large may deserve separate trigger logic. Proposed dual trigger: (EPS beat >= 5%) OR (EPS beat >= 2% AND guidance_raised=true AND stock_gap >= 5%). Needs backtest before config change. Do not tune min_beat_pct without data.
