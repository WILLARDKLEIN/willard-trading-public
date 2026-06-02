# Research Knowledge Base — Index

> Token-efficient index. Always in supervisor context. Detail in linked docs.
> Entries are caveman-compressed (~1 line each). Full doc <500 words.

## Strategies (research/strategies/)

| Strategy | Status | One-liner | Doc |
|----------|--------|-----------|-----|
| Womack | LIVE | Analyst-rec upgrades drift 2.4% over month; first 1-2 wks. Finnhub monthly recommendations diff. ATR brackets. | [womack.md](strategies/womack.md) |
| PEAD | LIVE | Earnings beat >5% + day-1 gap up >2% → 3-5d drift. Finnhub earnings calendar. | [pead.md](strategies/pead.md) |
| News-event upgrade | LIVE | Live upgrade headline → fast Womack-style entry (catches event before monthly aggregation). | [news_event.md](strategies/news_event.md) |
| 52w high breakout | DEFERRED | New 252d high + top 20% range + 1.5× volume. Needs price cache. | [high_52w.md](strategies/high_52w.md) |
| Overnight momentum | DEFERRED | Top-decile prior overnight + neg intraday → buy MOC. PDT-heavy. | (not yet) |
| Bollinger squeeze | SKIPPED | Bandwidth <20pct + breakout. Weak academic pedigree. | (not pursued) |
| RSI(2) mean rev | SKIPPED | RSI<5 in uptrend. Decayed since 2010. | (not pursued) |

## Backtests (research/backtests/)

| When | Strategy | Window | Result | Doc |
|------|----------|--------|--------|-----|
| - | - | - | - | (none yet) |

## Learnings (research/learnings/)

Append-only log of system observations + tuning decisions. Supervisor can `log_learning` per cycle.

| Date | Topic | Doc |
|------|-------|-----|
| 2026-05-15 | pdt_retrigger_interaction | [2026-05-15_pdt_retrigger_interaction.md](learnings/2026-05-15_pdt_retrigger_interaction.md) |
| 2026-05-15 | webull_suggestion_triple_fire | [2026-05-15_webull_suggestion_triple_fire.md](learnings/2026-05-15_webull_suggestion_triple_fire.md) |
| 2026-05-15 | governor_daily_reset_failure | [2026-05-15_governor_daily_reset_failure.md](learnings/2026-05-15_governor_daily_reset_failure.md) |
| 2026-05-15 | triple_fire_pattern_systemic | [2026-05-15_triple_fire_pattern_systemic.md](learnings/2026-05-15_triple_fire_pattern_systemic.md) |
| 2026-05-15 | lrcx_guidance_raise_near_trigger | [2026-05-15_lrcx_guidance_raise_near_trigger.md](learnings/2026-05-15_lrcx_guidance_raise_near_trigger.md) |
| 2026-05-15 | webull_suggestion_retrigger_cap_not_enforced | [2026-05-15_webull_suggestion_retrigger_cap_not_enforced.md](learnings/2026-05-15_webull_suggestion_retrigger_cap_not_enforced.md) |
| 2026-05-15 | cascade_clustering_recurring | [2026-05-15_cascade_clustering_recurring.md](learnings/2026-05-15_cascade_clustering_recurring.md) |
| 2026-05-15 | blacklist_watchlist_conflict_resolution_policy | [2026-05-15_blacklist_watchlist_conflict_resolution_policy.md](learnings/2026-05-15_blacklist_watchlist_conflict_resolution_policy.md) |
| 2026-05-15 | csco_beat_not_captured | [2026-05-15_csco_beat_not_captured.md](learnings/2026-05-15_csco_beat_not_captured.md) |
| 2026-05-15 | blacklist_watchlist_conflict_unresolved | [2026-05-15_blacklist_watchlist_conflict_unresolved.md](learnings/2026-05-15_blacklist_watchlist_conflict_unresolved.md) |
| 2026-05-15 | supervisor_heat_check_2026_05_15 | [2026-05-15_supervisor_heat_check_2026_05_15.md](learnings/2026-05-15_supervisor_heat_check_2026_05_15.md) |
| 2026-05-15 | lite_photonics_ai_dc_catalyst_alignment | [2026-05-15_lite_photonics_ai_dc_catalyst_alignment.md](learnings/2026-05-15_lite_photonics_ai_dc_catalyst_alignment.md) |
| 2026-05-15 | cross_track_blindness_csco_day1 | [2026-05-15_cross_track_blindness_csco_day1.md](learnings/2026-05-15_cross_track_blindness_csco_day1.md) |
| 2026-05-15 | csco_pead_dual_trigger_thesis | [2026-05-15_csco_pead_dual_trigger_thesis.md](learnings/2026-05-15_csco_pead_dual_trigger_thesis.md) |
| 2026-05-15 | csco_pead_entry_candidate | [2026-05-15_csco_pead_entry_candidate.md](learnings/2026-05-15_csco_pead_entry_candidate.md) |
| 2026-05-15 | hal_blacklist_precedence_confirmed | [2026-05-15_hal_blacklist_precedence_confirmed.md](learnings/2026-05-15_hal_blacklist_precedence_confirmed.md) |
| 2026-05-15 | meta_dip_buy_trigger_inversion | [2026-05-15_meta_dip_buy_trigger_inversion.md](learnings/2026-05-15_meta_dip_buy_trigger_inversion.md) |
| 2026-05-15 | pead_cold_start_bug_root_cause | [2026-05-15_pead_cold_start_bug_root_cause.md](learnings/2026-05-15_pead_cold_start_bug_root_cause.md) |
| 2026-05-15 | hal_blacklist_resolved | [2026-05-15_hal_blacklist_resolved.md](learnings/2026-05-15_hal_blacklist_resolved.md) |
| 2026-05-15 | earnings_beat_cluster_may_15 | [2026-05-15_earnings_beat_cluster_may_15.md](learnings/2026-05-15_earnings_beat_cluster_may_15.md) |
| 2026-05-15 | retrigger_fatigue_suppression_lift | [2026-05-15_retrigger_fatigue_suppression_lift.md](learnings/2026-05-15_retrigger_fatigue_suppression_lift.md) |
| 2026-05-14 | blacklist_watchlist_conflict_resolution_policy | [2026-05-14_blacklist_watchlist_conflict_resolution_policy.md](learnings/2026-05-14_blacklist_watchlist_conflict_resolution_policy.md) |
| 2026-05-14 | cycle_0233_retrigger_saturation | [2026-05-14_cycle_0233_retrigger_saturation.md](learnings/2026-05-14_cycle_0233_retrigger_saturation.md) |
| 2026-05-14 | csco_pead_beat_below_threshold_2026_05_15 | [2026-05-14_csco_pead_beat_below_threshold_2026_05_15.md](learnings/2026-05-14_csco_pead_beat_below_threshold_2026_05_15.md) |
| 2026-05-14 | hal_watchlist_blacklist_conflict_unresolved | [2026-05-14_hal_watchlist_blacklist_conflict_unresolved.md](learnings/2026-05-14_hal_watchlist_blacklist_conflict_unresolved.md) |
| 2026-05-14 | csco_pead_candidate_scout | [2026-05-14_csco_pead_candidate_scout.md](learnings/2026-05-14_csco_pead_candidate_scout.md) |
| 2026-05-14 | csco_post_beat_scouting | [2026-05-14_csco_post_beat_scouting.md](learnings/2026-05-14_csco_post_beat_scouting.md) |
| 2026-05-14 | hal_blacklist_unresolved | [2026-05-14_hal_blacklist_unresolved.md](learnings/2026-05-14_hal_blacklist_unresolved.md) |
| 2026-05-14 | csco_pead_scanner_triple_failure | [2026-05-14_csco_pead_scanner_triple_failure.md](learnings/2026-05-14_csco_pead_scanner_triple_failure.md) |
| 2026-05-14 | coin_bounce_status | [2026-05-14_coin_bounce_status.md](learnings/2026-05-14_coin_bounce_status.md) |
| 2026-05-14 | hal_blacklist_contradiction | [2026-05-14_hal_blacklist_contradiction.md](learnings/2026-05-14_hal_blacklist_contradiction.md) |
| 2026-05-14 | mrvl_retrigger_excess | [2026-05-14_mrvl_retrigger_excess.md](learnings/2026-05-14_mrvl_retrigger_excess.md) |
| 2026-05-14 | csco_pead_scout | [2026-05-14_csco_pead_scout.md](learnings/2026-05-14_csco_pead_scout.md) |
| 2026-05-14 | 2026-05-14_retrigger_fatigue_confirmed | [2026-05-14_2026-05-14_retrigger_fatigue_confirmed.md](learnings/2026-05-14_2026-05-14_retrigger_fatigue_confirmed.md) |
| 2026-05-14 | 2026-05-14_nvda_earnings_tail_risk | [2026-05-14_2026-05-14_nvda_earnings_tail_risk.md](learnings/2026-05-14_2026-05-14_nvda_earnings_tail_risk.md) |
| 2026-05-14 | blacklist_contradiction | [2026-05-14_blacklist_contradiction.md](learnings/2026-05-14_blacklist_contradiction.md) |
| 2026-05-14 | cross_track_position_blindness | [2026-05-14_cross_track_position_blindness.md](learnings/2026-05-14_cross_track_position_blindness.md) |
| 2026-05-14 | pead_eps_beat_threshold_too_tight | [2026-05-14_pead_eps_beat_threshold_too_tight.md](learnings/2026-05-14_pead_eps_beat_threshold_too_tight.md) |
| 2026-05-14 | csco_post_beat_pead_watch | [2026-05-14_csco_post_beat_pead_watch.md](learnings/2026-05-14_csco_post_beat_pead_watch.md) |
| 2026-05-14 | csco_extended_post_beat | [2026-05-14_csco_extended_post_beat.md](learnings/2026-05-14_csco_extended_post_beat.md) |
| 2026-05-14 | csco_pead_emergence | [2026-05-14_csco_pead_emergence.md](learnings/2026-05-14_csco_pead_emergence.md) |
| 2026-05-14 | csco_pead_check | [2026-05-14_csco_pead_check.md](learnings/2026-05-14_csco_pead_check.md) |
| 2026-05-14 | PEAD cold-start-silent seeds same-day events into seen — prevents evaluation | [2026-05-14_pead_cold-start-silent_seeds_same-day_events_into_seen___pre.md](learnings/2026-05-14_pead_cold-start-silent_seeds_same-day_events_into_seen___pre.md) |
| 2026-05-14 | Day-1 smoke test: all 4 decisions were validation fires, not strategy signals | [2026-05-14_day-1_smoke_test__all_4_decisions_were_validation_fires__not.md](learnings/2026-05-14_day-1_smoke_test__all_4_decisions_were_validation_fires__not.md) |
| 2026-05-14 | news_event scanner does not capture PEAD setups | [2026-05-14_news_event_scanner_does_not_capture_pead_setups.md](learnings/2026-05-14_news_event_scanner_does_not_capture_pead_setups.md) |
| 2026-05-14 | mrvl_same_day_multi_fire | [2026-05-14_mrvl_same_day_multi_fire.md](learnings/2026-05-14_mrvl_same_day_multi_fire.md) |
| 2026-05-14 | CSCO PEAD candidate | [2026-05-14_csco_pead_candidate.md](learnings/2026-05-14_csco_pead_candidate.md) |
| 2026-05-14 | CSCO — first real PEAD candidate observed | [2026-05-14_csco___first_real_pead_candidate_observed.md](learnings/2026-05-14_csco___first_real_pead_candidate_observed.md) |
| 2026-05-14 | Initial system launch + first test fire | [2026-05-14_launch.md](learnings/2026-05-14_launch.md) |

---

## How supervisor uses this

INDEX.md ALWAYS loads into supervisor context (~1KB). Supervisor reads detail docs only when relevant:
- "Should I add COIN to Tradier list" → reads `strategies/news_event.md` for fit
- "PEAD signal pending NVDA" → reads `strategies/pead.md` for entry rule
- "What worked last month" → scans `backtests/` + `learnings/`

To save tokens, detail docs are also caveman-compressed. Aim <500 words per strategy doc.
