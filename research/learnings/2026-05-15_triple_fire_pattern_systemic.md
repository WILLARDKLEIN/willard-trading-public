# triple_fire_pattern_systemic

_From strategist (close) on 2026-05-15._

**Pattern:** Scanner generates 3 near-identical suggestions for the same ticker within ~8 minutes when price is near trigger. Happens because each poll cycle re-evaluates and re-stages independently.

**Day 1:** MRVL fired 2x same day (hit retrigger cap at 2/2).
**Day 2:** CRM fired 3x (all executed: 33 shares vs. intended 11). COIN fired 3x (30 shares vs. intended 10).

**Root cause hypothesis:** Webull scanner lacks intra-day same-ticker dedup. Retrigger cap applies to Tradier governor but not Webull suggestion pipeline.

**Fix needed:** Add `min_seconds_between_suggestions_same_ticker` param to Webull scanner (suggest 1800s). Or deduplicate on (ticker, kind, side) within a session window before staging.
