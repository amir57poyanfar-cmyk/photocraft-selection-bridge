@echo off
setlocal
cd /d "%~dp0"
set "PHOTO_DIR=E:\PhotoCraft"
set "CORE_EXE=%PHOTO_DIR%\photocraft_core.exe"
set "LAUNCHER_EXE=%PHOTO_DIR%\photocraft.exe"
set "ORIGINAL_EXE=%PHOTO_DIR%\photocraft_original.exe"

echo Restoring original PhotoCraft executable...
if exist "%ORIGINAL_EXE%" (
    move /Y "%ORIGINAL_EXE%" "%LAUNCHER_EXE%" >nul
    if errorlevel 1 (
        echo [ERROR] Could not restore photocraft.exe. Is PhotoCraft running?
        pause
        exit /b 1
    )
) else (
    echo [WARN] No backup found at %ORIGINAL_EXE%
)
if exist "%CORE_EXE%" del /Q "%CORE_EXE%" >nul 2>nul
echo Done. Your config.json and .venv were left alone.
pause
endlocal
