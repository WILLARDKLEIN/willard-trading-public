# Trading System Runbook

> **Audience:** Willard. Short reference for daily ops + when things break.
> **Last update:** 2026-05-14 (Womack scanner + Telegram 2-way + Telegram=Webull-only policy).

## 0. The 5 daemons

| Daemon | Role |
|--------|------|
| `monitor.py` | Track B (Webull) price triggers → Telegram suggestions |
| `bot_runner.py` | Telegram buttons + /commands + free-text LLM |
| `news_scanner.py` | Finnhub news polling, Webull-universe Telegram filter |
| `supervisor.py` | Agentic Claude cycle every 15 min |
| `scanner_womack.py` | Track A Tradier autonomous (analyst-revision strategy) |

Track A = Tradier sandbox autonomous. Driven by Womack scanner. **No Telegram pings.**
Track B = Webull manual. Driven by monitor.py. **All Telegram pings.**


---

## 1. What the system does (in one paragraph)

Four Python daemons run during ET market hours. `monitor.py` polls Tradier sandbox quotes for 14 Webull-track tickers and 5 Tradier-track tickers; on trigger hits, it either auto-submits a paper-money OTOCO bracket to Tradier (Track A) or sends a Telegram suggestion with LOGGED/SKIPPED buttons (Track B). `bot_runner.py` long-polls Telegram for button taps and journals decisions. `news_scanner.py` polls Finnhub every 10 min for 23 tickers and fires Telegram alerts on high-confidence catalysts (score ≥ 8, within 30 min). `supervisor.py` runs every 15 min, builds a context dossier from all daemon logs, invokes Claude via the `claude` CLI subprocess, and applies returned actions (proactive Telegram notes, watchlist edits, pause-Track-A flag). Real trades happen only via your manual Webull execution after a LOGGED button tap.

---

## 2. Best-use scenarios

### When Track A (autonomous Tradier sandbox) adds value
- **A/B testing your Webull picks.** Same watchlist mirrored. Compare paper outcomes vs real.
- **Trying riskier setups risk-free.** Tight stops, fast flips, sector momentum chases — see what works.
- **Building a confidence record before flipping to production money.** Per handoff §5, 4–8 weeks of sandbox before any real Tradier capital.
- **Bracket-order muscle memory.** Real Webull doesn't enforce stop+take at submit time. Tradier OTOCO does. Trains you to think in three legs.

### When Track B (Telegram Webull suggestion) adds value
- **Your actual money playbook.** Suggestions match handoff §3. You stay in control of every real-money click.
- **Anti-FOMO check.** If the alert fires, you have a pre-defined trigger + thesis. No improvising.
- **Post-trade journaling.** LOGGED button writes the decision so EOD reviews have data.

### When the supervisor adds value
- **Connecting news + price + thesis.** Daemon shows you AMD downgrade; supervisor says "AMD downgrade + position size 8%, consider trimming early." 
- **Pre-earnings windows.** Flags upcoming earnings 4 days out on held positions before you forget.
- **Sector cluster awareness.** Notices 3 semis dumping together, surfaces it even if no individual trigger hit.
- **Pausing Track A.** If macro vol spikes (CPI surprise, Fed jawbone), it can flip `.pause_tradier` so autonomous Tradier sits out.

### When NOT to trust the system
- **Earnings overnight on held position.** Daemon doesn't know your overnight P&L exposure. Manually close or hedge.
- **Major macro events.** CPI release, FOMC, jobs report — markets gap. Daemon polls every 30s at hottest cadence; can miss 1% moves in between ticks. Step in manually.
- **Halts and circuit breakers.** Daemon assumes prices are tradeable. They're not when halted.
- **Stale watchlist.** Trigger prices were set 2 months ago at very different levels. Re-tune monthly.

---

## 3. Daily routine

### Pre-market (08:00 – 09:30 ET)
1. Coffee + check phone: any 🧠 *Supervisor* note from overnight? Catalyst alerts?
2. Open Claude Code session: `trading status` — confirm all 4 daemons alive.
3. If anything red, see §5 troubleshooting.
4. Glance at futures: if down >1%, consider asking router to `pause tradier` for the day.

### Market open (09:30 ET)
- Daemon's `quiet_first_minutes_after_open: 15` blocks Track A buys until 09:45 by design. Don't override.
- Webull suggestions can fire any time. Don't act in the first 15 either (per hard rules).

### Mid-day (12:00 ET)
- Mid-day check on phone — supervisor has done ~2 cycles since open.
- Tap LOGGED on any Webull suggestion you executed.
- Tap SKIPPED on any you ignored — gives data for FOMO analysis.

### Close (15:50 – 16:00 ET)
- Daemon's `quiet_last_minutes_before_close: 10` blocks Track A buys after 15:50.
- If a Track A position is still open + you want to flatten before EOD: use `daemon/approve.py` CLI or manual Tradier UI.

### Post-close (16:30 ET +)
- Claude Code: ask "EOD review" → I'll pull `claude/eod_review.md` against today's logs.
- Check `logs/decisions.jsonl` for full day's record.

### Weekly (Sundays)
- Open `claude/morning_brief.md` style review for past week.
- Read `logs/supervisor.jsonl` — what did the agentic layer notice that you missed?
- Edit `config/watchlist_*.yaml` — tune trigger prices to current market reality.
- Decide if you want to migrate one ticker from Webull → Tradier list (or vice versa).

---

## 4. Will this run all week unattended? (Honest answer)

**Short:** No, not as currently configured. Three failure modes during normal weekdays:

| Failure mode | Probability per week | Fix needed |
|--------------|----------------------|------------|
| PC sleeps mid-day | ~high if power plan untouched | Set Windows power plan to never-sleep during 9:30am–4pm ET (manual) |
| PC reboot (Windows update, manual restart) | ~medium | Task Scheduler entry to relaunch `daemon/launch_all.ps1` at boot (not yet built) |
| Claude Code CLI auth expires | ~low (rare) | Manual `claude login` |
| Tradier sandbox token expires | ~low | New token at web.tradier.com/user/api, paste into `secrets/.env` |
| Telegram bot token rate-limit | ~very low | Pause news_scanner briefly |
| Finnhub free tier hit (60 calls/min) | ~very low at current 23-ticker cadence | Raise POLL_MINUTES in `news_scanner.py` |

**For true unattended week-long operation, you need either:**
1. Windows: Task Scheduler entry firing `launch_all.ps1` at boot + power-plan never-sleep schedule. ~10 min setup.
2. Or migrate daemons to a Linux Spark host on the tailnet (always-on). ~1 hour port.
3. Or accept "best-effort during sessions" mode — daemons run when Claude Code is open, miss alerts when it's not.

**Right now you're at option 3.** Each Claude Code session you open with the trigger phrase "launch trading daemons" spins them back up. Sessions close → daemons die.

### Set up Windows Task Scheduler (recommended for week-long ops)

```powershell
# Run once as admin to register the boot task:
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-ExecutionPolicy Bypass -WindowStyle Hidden -File C:\Users\Willard\willard-trading\daemon\launch_all.ps1"
$trigger = New-ScheduledTaskTrigger -AtLogon
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable
Register-ScheduledTask -TaskName "willard-trading-daemons" `
  -Action $action -Trigger $trigger -Settings $settings -RunLevel Highest
```

Then every PC boot relaunches all 4 daemons. Combine with never-sleep power plan = week-long unattended.

---

## 5. Troubleshooting matrix

### Symptom: No Telegram messages for hours during market hours

**Diagnose:**
```powershell
# Are daemons alive?
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*willard-trading*' } |
  Select-Object ProcessId, CommandLine
```

If empty → no daemons running. Run `launch_all.ps1`.

If present → check `logs/state.json` modification timestamp:
```powershell
(Get-Item C:\Users\Willard\willard-trading\logs\state.json).LastWriteTime
```
Should be <30 seconds old during market hours. If older → monitor stuck.

If `state.json` is fresh but no Telegram → check Telegram daemon log:
```powershell
Get-Content C:\Users\Willard\willard-trading\logs\daemon_logs\bot_runner.log -Tail 30
```

### Symptom: Track A keeps firing duplicate orders

Likely cause: `governor_state.json` got corrupted or wasn't reset for new day.

**Fix:**
```powershell
# Reset governor for current day. Daemon will re-init on next tick.
Remove-Item C:\Users\Willard\willard-trading\logs\governor_state.json
```

### Symptom: Supervisor cycles return no actions, even when news is hot

**Possible causes:**
1. `claude` CLI auth expired → run `claude login` in another terminal
2. Supervisor's parser couldn't extract JSON → check `logs/supervisor.jsonl` for `"error": "no JSON returned"` and look at `logs/daemon_logs/supervisor.log` for the raw response
3. Supervisor is being conservative → empty `actions: []` is by design when nothing actionable. Not a bug.

### Symptom: News scanner flooding Telegram again

Hopefully the cold-start fix prevents this, but if backfill triggers it:

```powershell
# Stop news scanner
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*news_scanner*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Bump up the seen-ids cache so any new articles look "old"
# (only do this if you trust today's coverage was OK)
# Or: just restart and tighten MIN_ALERT_SCORE / MAX_ALERTS_PER_CYCLE in news_scanner.py
```

### Symptom: Tradier sandbox API returning 401 Unauthorized

Token expired or revoked.

**Fix:**
1. Generate new sandbox token at https://web.tradier.com/user/api
2. Paste into `secrets/.env` over the line `TRADIER_TOKEN=...`
3. Restart all daemons

### Symptom: Pushover phone not buzzing (if you eventually wire it)

You haven't wired Pushover — Telegram replaced it. Ignore unless re-enabling.

### Symptom: Telegram button taps don't do anything

`bot_runner.py` not running. Buttons render fine (Telegram sends them) but the callback long-poll has nobody answering.

**Fix:** check `bot_runner.log` tail. If process died, relaunch via `launch_all.ps1`.

### Symptom: `pip install` SSL errors

Windows MITM cert chain (likely antivirus HTTPS inspection). Use:
```powershell
.venv\Scripts\pip.exe install --trusted-host pypi.org --trusted-host files.pythonhosted.org <package>
```

### Symptom: Python script SSL errors

The `truststore` import + `truststore.inject_into_ssl()` must be called BEFORE any HTTPS request. All daemons do this via `_boot.py`. If you add a new script, paste those two lines at top.

### Symptom: OTOCO bracket order parent cancel returns 400

Tradier quirk. Cancel children individually. Canceling stop leg of OCO pair auto-cancels its take-profit sibling.

```python
client.cancel_order(stop_leg_id)   # auto-cancels take_leg too
```

### Symptom: Sandbox order filled at price way better than limit

Tradier sandbox simulation quirk. Real production fills won't behave like that. Don't get attached to sandbox PnL.

---

## 6. Manual override commands

### Pause Track A immediately
```powershell
'{"ts": ' + ([DateTimeOffset]::Now.ToUnixTimeSeconds()) + ', "reason": "manual override"}' |
  Out-File C:\Users\Willard\willard-trading\logs\.pause_tradier -Encoding utf8
```
Or just ask router: "pause tradier".

### Resume Track A
```powershell
Remove-Item C:\Users\Willard\willard-trading\logs\.pause_tradier
```
Or ask router: "resume tradier".

### Force-close all open Tradier sandbox positions
```powershell
.\.venv\Scripts\python.exe -c "from dotenv import load_dotenv; load_dotenv('secrets/.env'); import sys; sys.path.insert(0, 'daemon'); import truststore; truststore.inject_into_ssl(); from tradier import Tradier; t = Tradier(); print(t.positions())"
# Then manually market-sell each via Tradier API or web UI.
```

### Mute all Telegram alerts for an hour
No built-in mute — but you can `/mute` the chat from inside the Telegram app for any duration. Daemons keep logging; you just don't hear them.

---

## 6b. Telegram 2-way commands

Text directly to @WolfonWallSt_Bot — bot replies threaded.

| Command | Action |
|---------|--------|
| `/status` | Daemon health snapshot, last supervisor cycle, pause flag |
| `/positions` | Current Tradier sandbox positions |
| `/trades` | Today's decisions (all tracks) |
| `/news NVDA` | Recent material news for a ticker |
| `/quote MRVL` | Current Tradier price |
| `/pause [reason]` | Pause Track A autonomous trades |
| `/resume` | Resume Track A |
| `/watch NVDA 220` | Add ticker dip-buy entry to Webull watchlist |
| `/supervisor` | Last supervisor cycle summary |
| `/alerts` | Recent price alerts fired |
| `/help` | Command list |

**Plain English fallback:** any text not starting with `/` pipes to `claude -p` headless with full state context. Examples:
- "is AMD a buy here"
- "what did i log today"
- "summary of last hour"
- "what's NVDA doing pre-earnings"

~10s round-trip via Haiku. State context auto-built from logs.

State changes via Telegram are limited to read-only or low-stakes (pause flag, watchlist add). Anything riskier (production orders, daemon restart) must be done from the laptop CLI.

## 7. Files you may want to edit

| File | When |
|------|------|
| `config/watchlist_webull.yaml` | Adding / removing a real-money playbook ticker |
| `config/watchlist_tradier.yaml` | Tuning autonomous picks. Diverge from Webull list as agent finds setups. |
| `config/governor.yaml` | Loosening / tightening Track A caps. |
| `config/thresholds.yaml` | Adjusting heat-band cadence + cooldown. |
| `config/rules.yaml` | Discipline rules — first-15-min, max-chase, FOMO rules. |
| `claude/supervisor_prompt.md` | Re-shaping how the agentic layer thinks. |

Edits take effect on next daemon restart. Currently no hot-reload — improvement opportunity.

---

## 8. Memory + router

When you start a new Claude Code session, just say `trading status` or `router on`. Memory file `trading_agent_router.md` activates the router protocol. Claude will:
1. Check daemon health
2. Surface stale state if anything is dead
3. Take read-only actions without asking
4. Confirm before state changes
5. Refuse autonomous prod-money actions

If daemons aren't running: say `launch trading daemons` → router runs `daemon/launch_all.ps1`.

---

## 9. Health-check one-liner

```powershell
cd C:\Users\Willard\willard-trading
Write-Host "=== Daemons ==="
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*willard-trading*' } |
  Select-Object ProcessId, @{N='Script';E={ ($_.CommandLine -split '\\')[-1] }} |
  Format-Table -AutoSize
Write-Host "=== state.json age ==="
"$([math]::Round(((Get-Date) - (Get-Item logs\state.json).LastWriteTime).TotalSeconds, 0)) seconds"
Write-Host "=== Last supervisor cycle ==="
Get-Content logs\supervisor.jsonl | Select-Object -Last 1 | ConvertFrom-Json | Select-Object ts, @{N='summary';E={$_.parsed.summary}}
Write-Host "=== Last 3 decisions ==="
Get-Content logs\decisions.jsonl | Select-Object -Last 3
```

Save as `daemon\status.ps1` if you want a quick shortcut.

---

## 10. When to call for human help

Email me / Telegram me / re-engage Claude if:
- Sandbox balance ever goes negative (governor bug)
- Production env reaches sandbox spending without explicit flip
- Supervisor starts making bizarre recommendations
- News scanner backfill flood recurs
- Telegram bot stops responding to button taps for >24h
- Any daemon shows repeating stack traces in its log

Otherwise just let it run + tune weekly.
