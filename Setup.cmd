@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
echo Installing WuWa Screen Translator from official PyPI packages.
if exist ".venv\Scripts\python.exe" goto install
where py.exe >nul 2>nul
if errorlevel 1 goto missing
py -3.13 -c "import struct; assert struct.calcsize('P')==8"
if errorlevel 1 goto missing
py -3.13 -m venv .venv
if errorlevel 1 goto failed
:install
".venv\Scripts\python.exe" -m pip --isolated install --disable-pip-version-check --index-url https://pypi.org/simple --only-binary=:all: -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m unittest discover -v
if errorlevel 1 goto failed
type nul > ".venv\wuwa-ready-1.3.0"
echo Setup complete.
if /i "%~1"=="--setup-only" exit /b 0
call Start.cmd
exit /b %errorlevel%
:missing
echo Python 3.13 x64 with Python Launcher and Tcl/Tk is required.
echo Official download: https://www.python.org/downloads/windows/
pause
exit /b 1
:failed
echo Setup or tests failed. See the message above.
pause
exit /b 1
