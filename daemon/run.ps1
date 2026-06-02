# Launch daemon. Run from willard-trading root or anywhere.
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not (Test-Path "$root\.venv")) {
    Write-Host "Creating venv with Python 3.11..."
    py -3.11 -m venv "$root\.venv"
    & "$root\.venv\Scripts\pip.exe" install --upgrade pip
    & "$root\.venv\Scripts\pip.exe" install -r "$root\requirements.txt"
}
& "$root\.venv\Scripts\python.exe" "$root\daemon\monitor.py"
