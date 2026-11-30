@echo off
setlocal
cd /d "%~dp0.."
set "P6A_PYTHON=%CD%\.venv\Scripts\python.exe"
set "P6A_PYTHON_VERSION="
if not exist "%P6A_PYTHON%" set "P6A_PYTHON=%TEMP%\ops-rag-p0-test-runtime\python.exe"
if not exist "%P6A_PYTHON%" (
    where py >nul 2>&1
    if errorlevel 1 (
        echo Python 3.12 and the project dependencies are required. See README.md.
        exit /b 2
    )
    set "P6A_PYTHON=py"
    set "P6A_PYTHON_VERSION=-3.12"
)
if "%~1"=="" (
    "%P6A_PYTHON%" %P6A_PYTHON_VERSION% -B -m eval.p6a --scope test --baseline fixtures\synthetic\p6a\test-baseline.json --current fixtures\synthetic\p6a\test-current.json
) else (
    "%P6A_PYTHON%" %P6A_PYTHON_VERSION% -B -m eval.p6a %*
)
exit /b %ERRORLEVEL%
