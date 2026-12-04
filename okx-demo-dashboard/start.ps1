$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

# Stop any existing process listening on port 8512
$conns = Get-NetTCPConnection -LocalPort 8512 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conns) {
    Write-Host "Stopping existing process on port 8512 (PID $($c.OwningProcess))..."
    Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 500

Write-Host "Starting OKX Demo Quantitative Dashboard at http://127.0.0.1:8512 ..."
Set-Location $Root
& "$Root\.venv\Scripts\python.exe" "$Root\server.py"
