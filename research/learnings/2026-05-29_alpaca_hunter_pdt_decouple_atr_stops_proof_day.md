# alpaca_hunter_pdt_decouple_atr_stops_proof_day

_From session work on 2026-05-29 (commit c0f8eac)._

# alpaca_hunter_pdt_decouple_atr_stops_proof_day

**Context.** Yesterday's diagnosis: hunter sat at 3/8 slots, 70% cash idle, because the entry-pause gate `dt_remaining <= PDT_ENTRY_RESERVE` fired 67× per session and blocked all new entries the moment `daytrade_count` hit 2. Two coupled fixes shipped (`daemon/alpaca_hunter.py` + `daemon/alpaca.py`):

1. **Entry-decouple** — removed the blanket entry-pause. Opening an empty slot is not a day-trade; only same-day round-trips are. Same-day stops already defer overnight via `pdt_ok_to_close`, so the entry-pause was redundant caution.
2. **ATR-scaled stops** — replaced flat 4% stop with `1.5 * ATR(14)/price`, floored 4%, capped 12%. Flat 4% noise-tripped the 3-30% daily movers the hunter picks. Added `Alpaca.bars()` (data API requires explicit `start` date or returns a single bar — real bug fixed in passing).

## Proof-day results (Fri 2026-05-29, paper)

**Cash-idle problem SOLVED.** Slots 3 → 6 → 7 → **8** across the session, all at `daytrade_count` 2 then 3 — the exact state where the old code froze. Zero `[HUNTER PDT]` entry-pauses (vs 67 yesterday). Cash 70% idle → **19% idle.**

**Fix #2 both sides demonstrated live on MX.** MX (semis, +29.6% gainer at entry, ATR stop computed 11.4% → 11.1% intraday) was held through -5%, -7%, -8% without noise-cutting, then `[HUNTER EXIT] MX stop (11.1%) plpc=-11.51%` fired exactly at threshold. Flat 4% would have cut MX at -4% AND burned a day-trade (it was same-day). Per-name stops measured live: MX 11.4%, SMCX 9.7%, QBTS 8.6%, NTAP 4.0%, CZR 4.0%, TQQQ 5.0%.

**PDT close-side defer — all four cases observed:**
- **Prior-day stop:** MX → executed immediately (no PDT cost).
- **Same-day stop, dt=3 → DEFERRED overnight:** `[HUNTER PDT-HOLD] NTAP -4.4% — stop blocked, day-trade budget 0; holding overnight`. This is the live proof of fix #1's premise: the entry-pause was redundant *because* same-day stops defer safely.
- **Same-day take, dt=3 → DEFERRED overnight, ran further:** `[HUNTER PDT-HOLD] ONDS +12.9%` — couldn't harvest at +8%, ran to +12.9% while deferred. Net-positive in this instance.
- **Same-day take, dt=3 → DEFERRED overnight, gave back:** RDW peaked +11.5%, gave back to ~+9% before close. Net-negative in this instance.

PDT close-side defer is two-sided: deferred winners can run further OR give back. Inherent sub-$25K constraint, not a bug.

## Numbers
- Day P&L: **+$1.28** (equity $479.37 → $480.65). MX -$5.6 realized absorbed by winners' unrealized gains.
- Net unrealized at close **+$8.76**, peak **+$10.20**.
- Day-trades used: **1** (MX same-day round-trip). Everything else opened or rode overnight.
- Peak slots: **8/8** (full book), end-of-day **8/8** riding to Monday.

## Open item: Fix #3 (NOT shipped) — TOP PRIORITY next build

Active-source candidates from `Alpaca.most_actives()` carry `pct=None`. Haiku and Sonnet repeatedly reject rotations into them ("no momentum data — can't confirm setup"). Today:
- ~10+ blocked rotations during the session.
- Critical case: Haiku judged MX a loser at -2.7% and tried 6× to rotate it out (→ F, → SOXS, → F, etc.). Every target was pct-None, every rotation rejected. MX rode -2.7% → -11.5% → ATR stop. Blocked-exit cost ≈ extra ~4–7% on the position ≈ **~$2-3 on this one trade**.

Fix: fetch a quote/pct for active-source candidates before offering them to the LLM, OR drop the active source entirely from discovery. Either is cheap.

## Strategy tension worth naming

A short-term momentum strategy on a sub-$25K PDT-constrained account self-defeats: parabolic picks invite stops, same-day stops are day-trades, three day-trades exhaust the 5-day PDT budget, then *the entry side froze* (now fixed) but the close side still defers takes overnight. Today's fix lets the book fill; the deeper question is whether the hunter should lean swing-bias (deliberately hold overnight) to dodge PDT entirely. Not actioned today — observation only.

## Files / commit
- `daemon/alpaca_hunter.py` — drop entry-pause gate; add `atr_stop_pct()` + ATR stop in the stop-loss loop; drop unused `PDT_ENTRY_RESERVE`.
- `daemon/alpaca.py` — add `bars()` with default `start` lookback (required or API returns 1 bar).
- `tools/_test_atr_stop.py` — reusable regression check against held positions + known high-vol names.
- Commit: `c0f8eac` on `newsfeed-datalayer`.
