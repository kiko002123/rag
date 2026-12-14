@echo off
setlocal
cd /d "%~dp0" || exit /b 2
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if exist "tools\diagnose\.runtime\python.exe" set "PY=tools\diagnose\.runtime\python.exe"
"%PY%" -B -X utf8 -m src.kb %*
exit /b %errorlevel%
