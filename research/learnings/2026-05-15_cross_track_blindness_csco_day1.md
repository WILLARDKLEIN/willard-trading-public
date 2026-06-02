# cross_track_blindness_csco_day1

_From strategist (escalated) on 2026-05-15._

Day-1 PEAD entry on CSCO blocked by cross-track blindness: CSCO in Webull holdings_margin, Tradier PEAD scanner cannot see it. Adding Tradier position = unintended double exposure. Fix required: PEAD scanner must load holdings_margin from watchlist_webull.yaml and exclude those tickers from 'not already held' check. Until fixed, all PEAD candidates that are also in Webull holdings need manual review before firing.
