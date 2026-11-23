@echo off
setlocal
cd /d "%~dp0.."
set "P0_ANNOTATION_PYTHON=%CD%\.venv\Scripts\python.exe"
if exist "%P0_ANNOTATION_PYTHON%" (
  "%P0_ANNOTATION_PYTHON%" -c "import fastapi, uvicorn, yaml" >nul 2>&1
  if not errorlevel 1 goto run
)
set "P0_ANNOTATION_PYTHON=%TEMP%\ops-rag-p0-test-runtime\python.exe"
if exist "%P0_ANNOTATION_PYTHON%" (
  "%P0_ANNOTATION_PYTHON%" -c "import fastapi, uvicorn, yaml" >nul 2>&1
  if not errorlevel 1 goto run
)
where py >nul 2>&1
if not errorlevel 1 goto system
echo Python for the annotation tool was not found.
pause
exit /b 1

:run
"%P0_ANNOTATION_PYTHON%" -m eval.annotation %*
goto done

:system
py -3.12 -m eval.annotation %*

:done
if not errorlevel 1 exit /b 0
echo The local annotation tool did not start.
pause
exit /b 1
