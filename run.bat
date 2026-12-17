@echo off
setlocal
chcp 65001 >nul
title BenchMax - Local LLM Benchmarker
cd /d "%~dp0"
echo.
echo ========================================
echo   BenchMax - Local LLM Benchmarker
echo   http://localhost:8000/
echo ========================================
echo.

set "PYTHONPATH=%~dp0"

if not exist "%~dp0.venv\Scripts\uvicorn.exe" (
    echo ERROR: Virtual environment not found at .venv\Scripts\uvicorn.exe
    echo        Run build.bat first to set up the environment.
    pause
    exit /b 1
)

if "%BENCHMAX_HOST%"=="" set "BENCHMAX_HOST=127.0.0.1"
if "%BENCHMAX_PORT%"=="" set "BENCHMAX_PORT=8000"
if "%BENCHMAX_RELOAD%"=="" set "BENCHMAX_RELOAD=0"

if "%BENCHMAX_RELOAD%"=="1" (
    "%~dp0.venv\Scripts\uvicorn.exe" backend.main:app --reload --host "%BENCHMAX_HOST%" --port "%BENCHMAX_PORT%"
) else (
    "%~dp0.venv\Scripts\uvicorn.exe" backend.main:app --host "%BENCHMAX_HOST%" --port "%BENCHMAX_PORT%"
)
