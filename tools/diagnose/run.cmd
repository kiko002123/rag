@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 2
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "DIAG_PY=%~dp0.runtime\python.exe"
if exist "%DIAG_PY%" if exist "%~dp0.runtime\packages\fastapi\__init__.py" goto ready
set "DIAG_PY=%CD%\.venv\Scripts\python.exe"
if exist "%DIAG_PY%" goto ready
set "DIAG_PY=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
set "DIAG_LIB=%LOCALAPPDATA%\Aiops\diagnose-358dc60\packages"
if exist "%DIAG_PY%" if exist "%DIAG_LIB%\fastapi\__init__.py" (
    set "PYTHONPATH=%DIAG_LIB%"
    goto ready
)
set "DIAG_PY="
for /f "delims=" %%P in ('where.exe python.exe 2^>nul ^| findstr.exe /i /v /l /c:"WindowsApps"') do if not defined DIAG_PY set "DIAG_PY=%%P"
if not defined DIAG_PY goto missing
:ready
"%DIAG_PY%" -B -X utf8 -c "import sys,importlib.util; sys.exit(0 if sys.version_info >= (3,12) and importlib.util.find_spec('tools.diagnose.run') else 1)" 2>nul
if errorlevel 1 goto missing
if /i "%~1"=="owner" goto owner
if /i "%~1"=="synthetic" goto synthetic
if /i "%~1"=="sample" goto sample
if /i "%~1"=="probes" goto probes
if /i "%~1"=="try" goto trial
if /i "%~1"=="llm" goto llm
if /i "%~1"=="deepseek" goto deepseek
if /i "%~1"=="dialogue" goto dialogue
if /i "%~1"=="replay" goto replay
if /i "%~1"=="llm-check" goto llmcheck
if /i "%~1"=="answer-check" goto answercheck
if /i "%~1"=="answer-demo" goto answerdemo
if /i "%~1"=="browser" goto browser
echo Usage: run.cmd sample ^| synthetic ^| owner ^| try ^| llm ^| deepseek ^| dialogue ^| replay ^| llm-check ^| answer-check ^| answer-demo ^| browser ^| probes
exit /b 2
:missing
echo {"diagnostic_failed":1,"stage":"startup","reason":"runtime_unavailable"}
exit /b 2
:owner
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run owner 2>nul
set "DIAG_EXIT=%errorlevel%"
if "%DIAG_EXIT%"=="0" exit /b 0
if "%DIAG_EXIT%"=="3" exit /b 3
if "%DIAG_EXIT%"=="4" exit /b 4
echo {"diagnostic_failed":1,"stage":"startup","exit_code":%DIAG_EXIT%}
exit /b 1
:sample
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run sample
exit /b %errorlevel%
:probes
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.probes
exit /b %errorlevel%
:synthetic
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run synthetic
exit /b %errorlevel%
:answerdemo
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run answer-demo 2>nul
exit /b %errorlevel%
:answercheck
set "PATH=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin;%PATH%"
set "NODE_PATH=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules;%NODE_PATH%"
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.answer_check
exit /b %errorlevel%
:llmcheck
set "PATH=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin;%PATH%"
set "NODE_PATH=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules;%NODE_PATH%"
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.trial_evidence
exit /b %errorlevel%
:dialogue
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.deepseek_trial --dialogue
exit /b %errorlevel%
:replay
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.deepseek_trial --replay-only
exit /b %errorlevel%
:deepseek
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.deepseek_trial
exit /b %errorlevel%
:llm
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run llm
exit /b %errorlevel%
:trial
echo [diagnose] Starting the local synthetic preview...
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run try
set "DIAG_EXIT=%errorlevel%"
if not "%DIAG_EXIT%"=="0" echo [diagnose] Preview exited with code %DIAG_EXIT%.
exit /b %DIAG_EXIT%
:browser
set "NODE_PATH=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules;%LOCALAPPDATA%\Aiops\diagnose-358dc60\a11y\node_modules"
"%DIAG_PY%" -B -X utf8 -m tools.diagnose.run browser
exit /b %errorlevel%
