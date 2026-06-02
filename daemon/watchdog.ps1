# OS-level watchdog — backstop for mass daemon death + failover heartbeat.
#
# health_checker.py auto-relaunches INDIVIDUAL dead daemons but cannot
# relaunch itself; a system-level event (sleep, network reset, process
# tree kill) can take down the whole stack with nothing left to recover it.
#
# Runs from a Windows Scheduled Task every 10 min. It:
#   1. Pushes a liveness heartbeat to the Spark failover standby.
#   2. Acts only on catastrophe — health_checker dead OR 4+ daemons gone —
#      so it does not fight health_checker over single-daemon recovery.
#   3. Before a catastrophe relaunch, checks the failover lease: if the
#      Spark has been promoted to primary, Windows must NOT relaunch.
#
# Install the task: daemon\install_watchdog.ps1
# Log: logs\watchdog.log

$root = "C:\Users\Willard\willard-trading"
$logfile = "$root\logs\watchdog.log"
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
$sparkHost = $env:SPARK_HOST   # e.g. 'user@host.tailnet.ts.net'
if (-not $sparkHost) { Write-Error "Set `$env:SPARK_HOST = 'user@host.tailnet.ts.net' before running."; exit 1 }
# ServerAlive* bounds the *transfer* too: ConnectTimeout only covers the
# TCP/auth handshake, so a stall after connect hangs scp forever (it did —
# wedged 42h holding the heartbeat file lock + blocking overlapping runs).
# Keepalive kills a dead transfer in ~10s (5s x 2).
$sshOpts = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
             '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2',
             '-o', 'StrictHostKeyChecking=accept-new')

$expected = @(
    'monitor', 'bot_runner', 'news_scanner', 'supervisor',
    'scanner_womack', 'scanner_news_event', 'scanner_pead',
    'position_manager', 'eod_report', 'strategist', 'hedge_manager',
    'outcome_labeler', 'health_checker', 'alpaca_hunter'
)

$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*$root*daemon*" }
$alive = @($procs | ForEach-Object {
    if ($_.CommandLine -match 'daemon[\\/]([\w_]+)\.py') { $matches[1] }
} | Sort-Object -Unique)

$missing = @($expected | Where-Object { $_ -notin $alive })
$healthDead = 'health_checker' -notin $alive

# --- Failover heartbeat: prove Windows liveness to the Spark standby ---
try {
    $hbFile = "$root\logs\.heartbeat.json"
    $hb = @{ ts = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
             host = 'windows'; alive = $alive.Count } |
        ConvertTo-Json -Compress
    Set-Content -Path $hbFile -Value $hb -NoNewline
    scp $sshOpts $hbFile "${sparkHost}:willard-trading/logs/.windows_heartbeat.json" 2>$null
} catch {
    Add-Content $logfile "$stamp heartbeat push failed: $_"
}

if ($missing.Count -eq 0) {
    Add-Content $logfile "$stamp OK - all $($expected.Count) alive"
    exit 0
}

# health_checker handles 1-3 single deaths itself. Only step in for
# catastrophe: health_checker itself down, or 4+ daemons gone.
if (-not $healthDead -and $missing.Count -lt 4) {
    Add-Content $logfile "$stamp WATCH - missing $($missing -join ',') - leaving to health_checker"
    exit 0
}

# Catastrophe. Check the failover lease first — if the Spark was promoted
# to primary, relaunching here would double-trade. Defer instead.
$leasePrimary = 'windows'
try {
    $leaseJson = ssh $sshOpts $sparkHost "cat willard-trading/logs/.primary_lease.json 2>/dev/null"
    if ($leaseJson) { $leasePrimary = ($leaseJson | ConvertFrom-Json).primary }
} catch {
    Add-Content $logfile "$stamp lease check failed (Spark unreachable) - assuming windows"
}

if ($leasePrimary -eq 'spark') {
    Add-Content $logfile "$stamp CATASTROPHE but Spark holds primary lease - NOT relaunching. Run failback.ps1 to reclaim."
    exit 0
}

Add-Content $logfile "$stamp CATASTROPHE - missing $($missing -join ',') (healthDead=$healthDead) - full relaunch"
try {
    & "$root\daemon\launch_all.ps1" *>> $logfile
    Add-Content $logfile "$stamp relaunch complete"
} catch {
    Add-Content $logfile "$stamp relaunch FAILED: $_"
    exit 1
}
exit 0
