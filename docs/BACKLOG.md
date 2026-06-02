# Project Backlog

Deferred items — not blocking, revisit when prioritized.

## 4. Finnhub paid tier — one-time history pull (~$50)

Subscribe to Finnhub paid for ~1 month, pull historical analyst
**recommendation** history and **earnings** history for the full Russell
3000, then cancel.

- **Why:** the Womack and PEAD backtesters currently cannot validate on
  real historical analyst/earnings data — only Tradier daily price bars.
  A history pull unlocks proper strategy backtesting.
- **Cost:** ~$50 one-time (one month, then cancel).
- **Blocked on:** nothing — purely a spend decision.
- **Do before:** committing real capital to either strategy.

## 5. Norgate Data subscription ($30-40/month)

Survivorship-bias-free historical market data for rigorous backtesting.

- **Why:** eliminates survivorship bias (delisted/acquired names) that
  inflates backtest results when using current-constituent lists.
- **Cost:** $30-40/month, ongoing.
- **Blocked on:** item 4 backtests first. Only subscribe if the cheap
  Finnhub-history backtests show a real edge worth refining.
- **Do after:** item 4 demonstrates the strategies have positive
  expectancy.

## 6. Failover split-brain arbiter — PRODUCTION GATE

The Spark failover (active-passive, see `docs/failover.md`) has one
known hole: if the Windows↔Spark link partitions while Windows is
healthy, the Spark cannot tell "Windows down" from "link down" and may
promote → both stacks trade → double orders.

**Fix:** an atomic external lease, reached by BOTH nodes over the public
internet (not via the Tailscale link that can partition).

- A node must hold + renew a lease (every ~30s, TTL ~90s) to BE primary.
- Cannot renew → lease expires → other node may acquire.
- A node that does not hold the lease stands its daemons down.
- **Fail-safe:** arbiter unreachable ⇒ stop trading, never self-promote.
- This makes split-brain impossible (atomic single-holder lock).

**NOT an LLM** — the arbiter is a lock, not a judgment call: needs
atomicity + determinism, which an LLM cannot give.

- **Cheapest build:** Upstash Redis free tier — `SET key val NX EX 90`
  over its REST API (plain HTTPS, works with existing requests +
  truststore, ~15 lines client). Alternatives: DynamoDB conditional
  writes, Cloudflare Durable Object, a $4/mo VPS lock endpoint.
- **Blocked on:** nothing technical — defer by choice.
- **Do before:** flipping `TRADIER_BASE` to production / real capital.
  Mandatory part of the production-cutover checklist. Current 30-min +
  2-check heuristic is acceptable for sandbox paper only.

---
_Added 2026-05-15. Items 1-3 from the universe-expansion review (defensive
hedge layer, PEAD→Russell 3000, Womack→Russell 1000) completed.
Item 6 added 2026-05-17 alongside the Spark failover build._
