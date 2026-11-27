@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM Start the toolbar directly, without going through PhotoCraft.
REM   run.bat            -> attach to a running PhotoCraft (or start one)
REM   run.bat --attach   -> toolbar only, against a running PhotoCraft
REM   run.bat file.png   -> open the file in PhotoCraft

set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

REM Prefer the launcher: it handles core startup, attach mode and logging.
"%PY%" launcher.py %*
if errorlevel 1 (
    echo.
    echo Launcher failed. See bridge.log for details.
    pause
)
endlocal
