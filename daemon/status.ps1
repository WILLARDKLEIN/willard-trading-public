# Quick daemon health snapshot.
# Run anytime from PowerShell:
#     powershell -ExecutionPolicy Bypass -File C:\Users\Willard\willard-trading\daemon\status.ps1

$root = "C:\Users\Willard\willard-trading"
Set-Location $root

Write-Host "=== Daemons running ===" -ForegroundColor Cyan
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*willard-trading*" }
if ($procs) {
    $procs | Select-Object ProcessId,
        @{N='Script'; E={ ($_.CommandLine -split '\\')[-1] }} |
        Format-Table -AutoSize
} else {
    Write-Host "(none -- run launch_all.ps1)" -ForegroundColor Yellow
}

Write-Host "=== state.json freshness ===" -ForegroundColor Cyan
if (Test-Path "$root\logs\state.json") {
    $age = [math]::Round(((Get-Date) - (Get-Item "$root\logs\state.json").LastWriteTime).TotalSeconds, 0)
    Write-Host "$age seconds old"
} else {
    Write-Host "(state.json missing)" -ForegroundColor Yellow
}

Write-Host "=== Last supervisor cycle ===" -ForegroundColor Cyan
if (Test-Path "$root\logs\supervisor.jsonl") {
    $last = Get-Content "$root\logs\supervisor.jsonl" | Select-Object -Last 1
    if ($last) {
        $obj = $last | ConvertFrom-Json
        $when = (Get-Date 01.01.1970).AddSeconds($obj.ts).ToString("HH:mm:ss")
        Write-Host "[$when] $($obj.parsed.summary)"
    }
} else {
    Write-Host "(no supervisor.jsonl yet)" -ForegroundColor Yellow
}

Write-Host "=== Last 5 decisions ===" -ForegroundColor Cyan
if (Test-Path "$root\logs\decisions.jsonl") {
    Get-Content "$root\logs\decisions.jsonl" | Select-Object -Last 5 | ForEach-Object {
        $d = $_ | ConvertFrom-Json
        $when = (Get-Date 01.01.1970).AddSeconds($d.ts).ToString("HH:mm:ss")
        Write-Host "[$when] $($d.track) $($d.side) $($d.qty) $($d.ticker) @ $($d.limit_price)"
    }
} else {
    Write-Host "(no decisions yet)" -ForegroundColor Yellow
}

Write-Host "=== Recent material news (last 5) ===" -ForegroundColor Cyan
if (Test-Path "$root\logs\news_feed.jsonl") {
    Get-Content "$root\logs\news_feed.jsonl" | Select-Object -Last 5 | ForEach-Object {
        $n = $_ | ConvertFrom-Json
        Write-Host "[$($n.ticker)/$($n.category)/s$($n.score)] $($n.headline)"
    }
} else {
    Write-Host "(no news_feed.jsonl yet)" -ForegroundColor Yellow
}

Write-Host "=== Track A state ===" -ForegroundColor Cyan
if (Test-Path "$root\logs\.pause_tradier") {
    $p = Get-Content "$root\logs\.pause_tradier" | ConvertFrom-Json
    Write-Host "PAUSED -- $($p.reason)" -ForegroundColor Red
} else {
    Write-Host "RUNNING (no pause flag)" -ForegroundColor Green
}
