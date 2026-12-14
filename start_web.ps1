# 干净启动网页：先关掉旧的 main.py，再启动当前目录服务
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\project_env.py"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*finrag_min_hand*main.py*' } |
  ForEach-Object {
    Write-Host "Stopping PID $($_.ProcessId)"
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
  }

Start-Sleep -Seconds 1
Write-Host "Starting: $PSScriptRoot\main.py"
& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\main.py"
