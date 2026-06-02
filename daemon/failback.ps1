# failback.ps1 — reclaim primary from the Spark after a failover.
#
# Run this on Windows once the Windows box is healthy again and you want
# it to resume as the primary trading host.
#
#   1. Tells the Spark to stop its daemon stack + flip the lease to windows
#   2. Relaunches the Windows daemon stack
#
# Until you run this, the Spark stays primary and the Windows watchdog
# deliberately will NOT relaunch (avoids double-trading).

$root = "C:\Users\Willard\willard-trading"
$sparkHost = $env:SPARK_HOST   # e.g. 'user@host.tailnet.ts.net'
if (-not $sparkHost) { Write-Error "Set `$env:SPARK_HOST = 'user@host.tailnet.ts.net' before running."; exit 1 }
$sshOpts = @('-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=accept-new')

Write-Host "Failback — standing down the Spark, reclaiming Windows primary..."
try {
    ssh $sshOpts $sparkHost "bash willard-trading/daemon/failback.sh"
} catch {
    Write-Host "WARNING: could not reach the Spark to stand it down: $_"
    Write-Host "Resolve Spark connectivity before relaunching Windows, or"
    Write-Host "you risk both stacks running. Aborting."
    exit 1
}

Write-Host "Relaunching the Windows daemon stack..."
& "$root\daemon\launch_all.ps1"
Write-Host ""
Write-Host "Failback complete — Windows is primary again."
