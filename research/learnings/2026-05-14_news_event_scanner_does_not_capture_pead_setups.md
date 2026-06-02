# news_event scanner does not capture PEAD setups

_From strategist (close) on 2026-05-14._

2026-05-14: CSCO earnings_beat scored 8 in news_feed but news_event scanner only routes `upgrade`/`analyst_pt_change` categories — `earnings_beat` skipped by design. Not a bug. PEAD scanner owns this signal path. Key implication: any earnings-blowout setup (CSCO type) only fires if scanner_pead.py catches it next morning. News-event scanner is Womack-companion only, not PEAD-companion. Ensure PEAD scanner universe covers large-cap networking / semis (CSCO, NVDA, etc.).
