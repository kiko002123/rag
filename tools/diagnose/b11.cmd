@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 2
set "B11=%LOCALAPPDATA%\Aiops\b11"
set "PATH=%B11%\native\Library\bin;%PATH%"
set "RAG_OCR_TESSDATA_DIR=%B11%\tessdata"
if /i "%~1"=="inspect" goto inspect
if /i "%~1"=="server" goto server
if not exist "%B11%\local-pass" exit /b 2
set /p "PGPASSWORD="<"%B11%\local-pass"
set "PGDATA=%B11%\b11-cluster"
"%B11%\native\Library\bin\pg_ctl.exe" status >nul 2>&1 || "%B11%\native\Library\bin\pg_ctl.exe" -l "%B11%\postgres.log" -o "-h 127.0.0.1 -p 56391" start -w || exit /b 2
set "B11_DATABASE_URL=postgresql+psycopg://b11:%PGPASSWORD%@127.0.0.1:56391/rag_p3_test_b11"
if /i "%~1"=="aiops" set "B11_DATABASE_URL=postgresql+psycopg://b11:%PGPASSWORD%@127.0.0.1:56391/aiops_rag"
set "PGPASSWORD="
set "PY=tools\diagnose\.runtime\python.exe"
if /i "%~1"=="aiops" goto aiops
if /i "%~1"=="demo" goto demo
if /i "%~1"=="qwen" goto qwen
if /i "%~1"=="try" (set "B11_DATABASE_URL=%B11_DATABASE_URL%_local") else (set "B11_DATABASE_URL=%B11_DATABASE_URL%_offline")
if /i "%~1"=="replay" goto replay
if /i "%~1"=="check" goto check
if /i not "%~1"=="try" exit /b 2
"%PY%" -B -X utf8 -m tools.diagnose.b11 --local-index --serve --minio
exit /b %errorlevel%
:check
"%PY%" -B -X utf8 -m tools.diagnose.b11 --local-index --offline
exit /b %errorlevel%
:replay
"%PY%" -B -X utf8 -m tools.diagnose.b11 --local-index --replay
exit /b %errorlevel%
:inspect
"tools\diagnose\.runtime\python.exe" -B -X utf8 -m tools.diagnose.b11 --inspect
exit /b %errorlevel%
:qwen
"%PY%" -B -X utf8 -m tools.diagnose.b11
exit /b %errorlevel%
:demo
set "B11_DATABASE_URL=%B11_DATABASE_URL%_demo"
"%PY%" -B -X utf8 -m tools.diagnose.b11 --demo
exit /b %errorlevel%
:aiops
if /i "%~2"=="demo" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --aiops --demo
) else if /i "%~2"=="preview" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --aiops --demo --serve
) else if /i "%~2"=="try" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --aiops --serve --minio
) else (
  exit /b 2
)
exit /b %errorlevel%
:server
set "PY=tools\diagnose\.runtime\python.exe"
if /i "%~2"=="demo" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --server --demo
) else if /i "%~2"=="preview" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --server --demo --serve
) else if /i "%~2"=="try" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --server --minio --serve
) else if /i "%~2"=="verify" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --server --verify --demo
) else if /i "%~2"=="check" (
  "%PY%" -B -X utf8 -m tools.diagnose.b11 --server --minio
) else (
  exit /b 2
)
exit /b %errorlevel%
