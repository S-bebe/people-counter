@echo off
rem Process all recordings from a memory card / folder, then open the dashboard.
rem Usage: double-click (asks for the folder) or drag the card folder onto this file.
rem        process-sd.bat E:\DCIM kamera1
chcp 65001 >nul
cd /d "%~dp0"

set "SRC=%~1"
if "%SRC%"=="" (
  echo.
  echo Kartadagi videolar papkasini kiriting, masalan  E:\   yoki  E:\DCIM
  set /p "SRC=Papka: "
)
set "CAM=%~2"
if "%CAM%"=="" set "CAM=kamera1"

if not exist "%SRC%\" (
  echo [!] Papka topilmadi: %SRC%
  pause
  exit /b 1
)

echo.
echo === Qayta ishlash: %SRC%  (kamera: %CAM%) ===
echo Oldin qayta ishlangan fayllar o'tkazib yuboriladi. To'xtatish: Ctrl+C (keyin shu joydan davom etadi).
echo.
".venv\Scripts\python.exe" -m people_counter --config config.yaml --source "%SRC%" --camera "%CAM%" --headless --no-api

echo.
echo === Tayyor. Natijalar uchun dashboard ochilmoqda (yopish: Ctrl+C) ===
".venv\Scripts\python.exe" -m people_counter --config config.yaml --source none --open-dashboard
pause
