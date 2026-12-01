@echo off
setlocal
cd /d "%~dp0.."
set "P2B_PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%P2B_PYTHON%" set "P2B_PYTHON=%TEMP%\ops-rag-p0-test-runtime\python.exe"
if not defined RAG_OCR_EXECUTABLE if exist "%TEMP%\aiops-ocr-f99ed92a2ae241dfb0ae24769145de71\env\Library\bin\tesseract.exe" (
    set "RAG_OCR_EXECUTABLE=%TEMP%\aiops-ocr-f99ed92a2ae241dfb0ae24769145de71\env\Library\bin\tesseract.exe"
    set "RAG_OCR_TESSDATA_DIR=%TEMP%\aiops-ocr-f99ed92a2ae241dfb0ae24769145de71\env\share\tessdata"
)
if exist "%P2B_PYTHON%" (
    "%P2B_PYTHON%" -B -m scripts.p2b_preview import %*
) else (
    py -3.12 -B -m scripts.p2b_preview import %*
)
exit /b %ERRORLEVEL%
