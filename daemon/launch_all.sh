#!/usr/bin/env bash
# Linux launcher for the trading daemon stack — Spark failover node.
# Parallel to launch_all.ps1 (Windows). Launches the 14 daemons detached
# via nohup. failover_watcher.py is NOT in this list — it is managed
# separately (systemd) and must survive a stack relaunch.
set -u

ROOT="$HOME/willard-trading"
PY="$ROOT/.venv/bin/python"
LOGS="$ROOT/logs/daemon_logs"
mkdir -p "$LOGS"

DAEMONS=(monitor bot_runner news_scanner supervisor scanner_womack
         scanner_news_event scanner_pead position_manager eod_report
         strategist hedge_manager outcome_labeler health_checker
         alpaca_hunter)

# Kill existing instances (explicit names — leaves failover_watcher alone).
for d in "${DAEMONS[@]}"; do
    pkill -f "daemon/$d.py" 2>/dev/null
done
sleep 2

# Rotate logs into archive (handles freed after the kill).
ARCHIVE="$LOGS/archive"
mkdir -p "$ARCHIVE"
STAMP=$(date +%Y%m%d-%H%M%S)
for f in "$LOGS"/*.log "$LOGS"/*.err; do
    [ -e "$f" ] || continue
    base=$(basename "$f")
    if [ -s "$f" ]; then
        mv "$f" "$ARCHIVE/${base%.*}.$STAMP.${base##*.}"
    else
        rm -f "$f"
    fi
done
ls -1t "$ARCHIVE" 2>/dev/null | tail -n +81 | while read -r old; do
    rm -f "$ARCHIVE/$old"
done

cd "$ROOT" || exit 1
for d in "${DAEMONS[@]}"; do
    nohup "$PY" -u "$ROOT/daemon/$d.py" \
        > "$LOGS/$d.log" 2> "$LOGS/$d.err" &
    echo "  launched $d (pid $!)"
done
echo "All ${#DAEMONS[@]} daemons launched on $(hostname)."
