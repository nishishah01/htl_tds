@echo off
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY if exist "%USERPROFILE%\anaconda3\python.exe" set "PY="%USERPROFILE%\anaconda3\python.exe""
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python was not found. Install it from python.org and run this file again.
  pause
  exit /b 1
)
if not exist "%LOCALAPPDATA%\TDSBuilder\Scripts\python.exe" (
  echo First run: setting up. This needs internet and happens only once.
  %PY% -m venv "%LOCALAPPDATA%\TDSBuilder"
)
"%LOCALAPPDATA%\TDSBuilder\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
"%LOCALAPPDATA%\TDSBuilder\Scripts\python.exe" app.py
pause
