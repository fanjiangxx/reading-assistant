@echo off
setlocal
cd /d "%~dp0" || exit /b 1
powershell.exe -NoProfile -File ".\tools\start_zhiye.ps1"
set "result=%errorlevel%"
if /i not "%~1"=="--no-pause" pause
exit /b %result%
