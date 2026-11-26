@echo off
setlocal
set "P0_WORKFLOW_DEFAULT="
cd /d "%~dp0.."
if "%~1"=="" goto verify
goto find_python

:verify
set "P0_WORKFLOW_DEFAULT=verify"

:find_python
set "P0_WORKFLOW_PYTHON=%CD%\.venv\Scripts\python.exe"
if exist "%P0_WORKFLOW_PYTHON%" goto run
set "P0_WORKFLOW_PYTHON=%TEMP%\ops-rag-p0-test-runtime\python.exe"
if exist "%P0_WORKFLOW_PYTHON%" goto run
where py >nul 2>&1
if not errorlevel 1 goto system
echo Python 3.12 and the project dependencies are required. See README.md.
if defined P0_WORKFLOW_DEFAULT pause
exit /b 1

:run
"%P0_WORKFLOW_PYTHON%" -B -m scripts.p0_workflow %P0_WORKFLOW_DEFAULT% %*
goto done

:system
py -3.12 -B -m scripts.p0_workflow %P0_WORKFLOW_DEFAULT% %*

:done
set "P0_WORKFLOW_EXIT=%ERRORLEVEL%"
if defined P0_WORKFLOW_DEFAULT pause
exit /b %P0_WORKFLOW_EXIT%
