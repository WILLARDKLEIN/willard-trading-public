# webull_suggestion_retrigger_cap_not_enforced

_From strategist (open) on 2026-05-15._

2026-05-15: CRM fired 3x and COIN fired 3x within seconds on Webull suggestion track — same saturation pattern as MRVL 2026-05-14. Governor `max_retriggers_per_ticker_per_day: 2` is not wired to the Webull suggestion staging path. Fix: scanner_webull (or equivalent) must check governor retrigger counts before staging a suggestion, same as Tradier path does before auto-submitting.
