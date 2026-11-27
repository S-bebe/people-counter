@echo off
rem People Counter: double-click to start with the laptop webcam (camera 0).
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -m people_counter --config config.yaml --source 0 --open-invite %*
echo.
echo Program stopped. Press any key to close this window.
pause >nul
