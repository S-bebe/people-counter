@echo off
rem People Counter: double-click to start (phone camera mode, opens the QR invite page).
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [!] .venv not found. Install first: python -m venv .venv ^&^& .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m people_counter --config config.yaml --open-invite %*
echo.
echo Program stopped. Press any key to close this window.
pause >nul

