# Register the watchdog Scheduled Task — user-scope, no admin needed.
# Runs watchdog.ps1 every 10 min while Willard is logged on.
# Re-run any time to refresh the task definition (uses /f to overwrite).

$root = "C:\Users\Willard\willard-trading"
$taskName = "WillardTradingWatchdog"
$watchdog = "$root\daemon\watchdog.ps1"

$action = "powershell.exe -ExecutionPolicy Bypass -WindowStyle Hidden -NonInteractive -File `"$watchdog`""

schtasks /create /tn $taskName /tr $action /sc minute /mo 10 /f

if ($LASTEXITCODE -eq 0) {
    Write-Host ""
    Write-Host "Watchdog task '$taskName' installed — runs every 10 min."
    Write-Host "Check:   schtasks /query /tn $taskName"
    Write-Host "Run now: schtasks /run /tn $taskName"
    Write-Host "Remove:  schtasks /delete /tn $taskName /f"
} else {
    Write-Host "schtasks failed (exit $LASTEXITCODE)."
}
