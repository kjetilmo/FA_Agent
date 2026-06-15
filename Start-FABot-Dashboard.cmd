@echo off
setlocal

set "REPO_DIR=%~dp0"
set "PYTHON=C:\ProgramData\Anaconda3\python.exe"
set "DASHBOARD_URL=http://127.0.0.1:8765/"

cd /d "%REPO_DIR%"

echo Restarting FA Bot dashboard from:
echo %CD%
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*fabot.dashboard*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

start "FA Bot Dashboard" "%PYTHON%" -m fabot.dashboard

timeout /t 2 /nobreak >nul
start "" "%DASHBOARD_URL%"

echo Dashboard starting at %DASHBOARD_URL%
echo You can close this window after the browser opens.
pause