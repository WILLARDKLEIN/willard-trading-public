# Failover — Windows primary / Spark standby

Active-passive failover for the trading daemon stack.

## Roles

- **Windows box** — primary. Runs the 12-daemon stack. Its scheduled-task
  watchdog (`watchdog.ps1`, every 10 min) pushes a liveness heartbeat to
  the Spark.
- **Spark standby** — Linux host on tailnet. Daemons installed but dormant.
  `failover_watcher.py` (systemd, `Restart=always`) watches the heartbeat.

Only ONE stack runs at a time. Active-active would double-trade: two
monitors firing OTOCO orders, two bot_runners stealing each other's
Telegram updates, two governors with split state.

## How failover happens

1. Windows watchdog scps `.windows_heartbeat.json` to the Spark every
   ~10 min.
2. Spark `failover_watcher` polls it every 5 min.
3. Heartbeat older than 30 min AND stale on 2 consecutive checks →
   `failover_watcher` claims the lease (`primary = spark`), runs
   `launch_all.sh`, and the Spark becomes the live stack.
4. A one-off Telegram alert fires: "FAILOVER … Spark promoted".
5. While the lease says `spark`, the Windows watchdog — even if Windows
   recovers — sees the lease and deliberately does NOT relaunch. No
   double-trading.

## Failback (manual)

Automatic failback would flap. To return primary to Windows once it is
healthy:

```
pwsh C:\Users\Willard\willard-trading\daemon\failback.ps1
```

This stops the Spark stack, flips the lease to `windows`, and relaunches
the Windows stack.

## State files

| File (on the Spark) | Meaning |
|---------------------|---------|
| `logs/.windows_heartbeat.json` | last heartbeat Windows pushed |
| `logs/.primary_lease.json` | `{"primary": "windows"\|"spark"}` |
| `logs/failover_watcher.log` | watcher decisions |

## Known limitation — split-brain on partition

If the Windows↔Spark link partitions while Windows is otherwise healthy,
the Spark cannot distinguish "Windows down" from "link down" and may
promote while Windows still trades. Mitigated by the 30-min + 2-check
threshold (a sustained ~40-min partition is required).

Acceptable for sandbox paper trading. **Before real capital**, this needs
a third-party arbiter (a cloud-hosted lease both nodes check) so the
isolated node can tell it has lost quorum and stand down.

## Spark deployment

- Code: `~/willard-trading` (deployed via `git archive` tarball)
- Env: `~/willard-trading/.venv` (PyYAML, requests, python-dotenv,
  truststore)
- Secrets: `~/willard-trading/secrets/.env`
- Watcher service: `systemctl --user status failover-watcher`
- Linux launch/stop: `daemon/launch_all.sh`, `daemon/stop_all.sh`

## Testing failover

1. `systemctl --user status failover-watcher` — confirm active.
2. `tail ~/willard-trading/logs/failover_watcher.log` — should read
   "dormant — windows primary".
3. To drill: stop the Windows watchdog task so heartbeats stop; within
   ~40 min the Spark promotes. Then run `failback.ps1` to restore.
