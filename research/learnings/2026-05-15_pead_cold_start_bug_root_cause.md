# pead_cold_start_bug_root_cause

_From strategist (escalated) on 2026-05-15._

Root cause confirmed via code audit (scanner_pead.py:272-279): `seen.add(k)` executes before `if cold: continue` check. All events on first cycle get tombstoned without evaluation, including same-day beats. Fix: move seen.add below cold check; during cold only seed events where ev_date < today - 1. Secondary bug: gap measure uses bars[-1]['close'] vs bars[-2]['close'] (close-to-close) not open-vs-prior-close as spec requires — use Tradier quote for today open. Both must be patched before next earnings window (NVDA 2026-05-20).
