# mrvl_retrigger_excess

MRVL fired 3× today: null track, webull, tradier. Trigger $155, price $181–182 (17% gap = cold by heat band). Governor max_retriggers_per_ticker_per_day = 2, violated. Likely: Womack + webull autonomous firing independently, or stale re-evaluation. Action for daemon tune: review Womack MRVL signal validity + webull autonomous logic. Consider tighter trigger ($170–175) to cut whipsaw.
