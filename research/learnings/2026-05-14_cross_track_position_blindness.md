# cross_track_position_blindness

_From strategist (escalated) on 2026-05-14._

PEAD 'not already held' filter checks Tradier positions only. CSCO is in Webull holdings_margin. System has no cross-track awareness — could double-position a ticker already held on Webull. Fix: PEAD scanner should also check watchlist_webull.yaml holdings_margin before firing.
