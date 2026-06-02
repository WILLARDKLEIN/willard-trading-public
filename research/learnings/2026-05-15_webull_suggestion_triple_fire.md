# webull_suggestion_triple_fire

_From strategist (close) on 2026-05-15._

# Webull Suggestion Triple-Fire Pattern

**Observed 2026-05-15:** Bounce loop staged 3 near-identical CRM suggestions in ~2 min (timestamps 1778852823, 1778852943, 1778853064) and 3 near-identical COIN suggestions in ~6 min. User executed all 6 manually.

**Root cause hypothesis:** Suggestion daemon re-scans while prior suggestion is still in 'staged' state and re-fires on same trigger cross. No dedup check against same-day staged/logged suggestions for same ticker.

**Fix needed:** Before staging a new Webull suggestion, check if ticker already has a staged or logged entry from today. If yes, suppress. One bounce entry per ticker per day is the intended behavior.

**Impact:** User held 33 CRM + 30 COIN vs intended 11 + 10. Stop/take brackets still valid but position size 3x larger than designed.
