@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto setup
if not exist ".venv\wuwa-ready-1.3.0" goto setup
goto launch
:setup
call Setup.cmd --setup-only
if errorlevel 1 exit /b 1
:launch
start "" /min ".venv\Scripts\python.exe" app.py
exit /b 0
