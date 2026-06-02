# blacklist_watchlist_conflict_unresolved

HAL + LITE appear in both watchlist (active triggers) and blacklist_recent_sells. Creates trade-block at market open if either triggers. Decision needed: (a) deprecate blacklist for these, remove entries, (b) remove from watchlist, or (c) blacklist always blocks watchlist entries.

Current exposure: HAL 41.245 ~3% from 40 trigger (warm), LITE 1009.25 ~3% from 980 trigger (warm). Both at risk of firing within first 30–60 min of open.
