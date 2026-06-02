# Launch all 4 daemons as detached background jobs.
# Usage from a fresh terminal:
#     powershell -ExecutionPolicy Bypass -File C:\Users\Willard\willard-trading\daemon\launch_all.ps1
# OR from inside Claude Code:
#     ask: "launch trading daemons" — router will run this script.

$root = "C:\Users\Willard\willard-trading"
$py = "$root\.venv\Scripts\python.exe"
$logs = "$root\logs\daemon_logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

$daemons = @(
    @{ name = "monitor"; script = "daemon\monitor.py" },
    @{ name = "bot_runner"; script = "daemon\bot_runner.py" },
    @{ name = "news_scanner"; script = "daemon\news_scanner.py" },
    @{ name = "supervisor"; script = "daemon\supervisor.py" },
    @{ name = "scanner_womack"; script = "daemon\scanner_womack.py" },
    @{ name = "scanner_news_event"; script = "daemon\scanner_news_event.py" },
    @{ name = "scanner_pead"; script = "daemon\scanner_pead.py" },
    @{ name = "position_manager"; script = "daemon\position_manager.py" },
    @{ name = "eod_report"; script = "daemon\eod_report.py" },
    @{ name = "strategist"; script = "daemon\strategist.py" },
    @{ name = "hedge_manager"; script = "daemon\hedge_manager.py" },
    @{ name = "outcome_labeler"; script = "daemon\outcome_labeler.py" },
    @{ name = "health_checker"; script = "daemon\health_checker.py" },
    @{ name = "alpaca_hunter"; script = "daemon\alpaca_hunter.py" }
)

# Kill any existing instances first
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*$root*daemon*" } |
    ForEach-Object {
        Write-Host "Killing existing PID $($_.ProcessId)"
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
Start-Sleep -Seconds 2

# Rotate logs into archive AFTER the kill — file handles are released now.
# Start-Process -RedirectStandardOutput truncates on launch, so without
# this a relaunch / watchdog recovery would wipe the crash-time logs.
$archive = "$logs\archive"
New-Item -ItemType Directory -Force -Path $archive | Out-Null
$rotateStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Get-ChildItem -Path $logs -Filter *.log -File -ErrorAction SilentlyContinue |
    ForEach-Object {
        if ($_.Length -gt 0) {
            Move-Item $_.FullName "$archive\$($_.BaseName).$rotateStamp.log" -Force -ErrorAction SilentlyContinue
        } else {
            Remove-Item $_.FullName -Force -ErrorAction SilentlyContinue
        }
    }
Get-ChildItem -Path $logs -Filter *.err -File -ErrorAction SilentlyContinue |
    ForEach-Object {
        if ($_.Length -gt 0) {
            Move-Item $_.FullName "$archive\$($_.BaseName).$rotateStamp.err" -Force -ErrorAction SilentlyContinue
        } else {
            Remove-Item $_.FullName -Force -ErrorAction SilentlyContinue
        }
    }
# Prune archive to the 80 newest files
Get-ChildItem -Path $archive -File -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -Skip 80 |
    Remove-Item -Force -ErrorAction SilentlyContinue

foreach ($d in $daemons) {
    $stdout = "$logs\$($d.name).log"
    $stderr = "$logs\$($d.name).err"
    $args = "-u $root\$($d.script)"
    Write-Host "Launching $($d.name)..."
    $p = Start-Process -FilePath $py -ArgumentList $args `
                        -WorkingDirectory $root `
                        -RedirectStandardOutput $stdout `
                        -RedirectStandardError $stderr `
                        -WindowStyle Hidden `
                        -PassThru
    Write-Host "  $($d.name) PID = $($p.Id)"
}

Write-Host ""
Write-Host "All $($daemons.Count) daemons launched."
Write-Host "Logs: $logs"
Write-Host "Status check: type 'trading status' in Claude Code."
