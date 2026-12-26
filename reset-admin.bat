@echo off
cd /d "%~dp0"
if not exist "%LOCALAPPDATA%\TDSBuilder\Scripts\python.exe" (
  echo Run start.bat once first.
  pause
  exit /b 1
)
"%LOCALAPPDATA%\TDSBuilder\Scripts\python.exe" app.py --reset-admin
pause
