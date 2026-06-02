# blacklist_watchlist_conflict_resolution_policy

_From strategist (escalated) on 2026-05-15._

## Policy: blacklist vs. watchlist conflict

**Rule:** `blacklist_recent_sells` wins by default. Supervisor must NOT fire alerts on a ticker unless it appears in BOTH lists simultaneously.

**Exception:** A dip_buy entry whose `thesis` field contains 'regret' or includes `bypass_blacklist: true` overrides the blacklist. This signals deliberate re-entry after a sell.

**LITE case (2026-05-15):** Thesis = 'sold from IRA, regret' → removed from blacklist. Dip-buy at $980 is intentional.

**HAL case (2026-05-15):** HAL had NO dip_buy entry — supervisor phantom-conflict detection was buggy. HAL remains blacklisted. Bug: supervisor needs to verify ticker exists in BOTH structures before raising conflict alert.
