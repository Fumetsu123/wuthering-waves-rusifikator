@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
if not exist ".venv\Scripts\python.exe" (
  echo Run Setup.cmd or Start.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" app.py --ocr-test
set "rc=%errorlevel%"
pause
exit /b %rc%
