#!/usr/bin/env bash
# Stop the trading daemon stack — Linux / Spark. Leaves failover_watcher
# running (it manages promotion and must survive).
set -u

DAEMONS=(monitor bot_runner news_scanner supervisor scanner_womack
         scanner_news_event scanner_pead position_manager eod_report
         strategist hedge_manager outcome_labeler health_checker
         alpaca_hunter)

for d in "${DAEMONS[@]}"; do
    pkill -f "daemon/$d.py" 2>/dev/null
done
echo "stopped ${#DAEMONS[@]} trading daemons on $(hostname)"
