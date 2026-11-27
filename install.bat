@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo   PhotoCraft Selection ^& Patch Bridge - Installer
echo ============================================================
echo.

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "PHOTO_DIR=E:\PhotoCraft"

set "CORE_EXE=%PHOTO_DIR%\photocraft_core.exe"
set "LAUNCHER_EXE=%PHOTO_DIR%\photocraft.exe"
set "ORIGINAL_EXE=%PHOTO_DIR%\photocraft_original.exe"
set "REAL_EXE=%PHOTO_DIR%\PhotoCraft.real.exe"

echo   App folder   : %APP_DIR%
echo   PhotoCraft   : %PHOTO_DIR%
echo.

if not exist "%PHOTO_DIR%" (
    echo [ERROR] PhotoCraft folder not found: %PHOTO_DIR%
    pause
    exit /b 1
)

REM ------------------------------------------------- 1. preserve original binary
echo [1/5] Preparing the PhotoCraft binary...

REM The ai-scatch wrapper used PhotoCraft.real.exe. Keep that name intact.
if exist "%REAL_EXE%" (
    echo       Found ai-scatch original: PhotoCraft.real.exe
    if not exist "%ORIGINAL_EXE%" (
        copy /Y "%REAL_EXE%" "%ORIGINAL_EXE%" >nul
    )
) else (
    if exist "%ORIGINAL_EXE%" (
        echo       Original preserved: photocraft_original.exe
    ) else (
        REM No backup yet. photocraft_core.exe is the real binary if present.
        if exist "%CORE_EXE%" (
            echo       Using photocraft_core.exe as the original source.
            copy /Y "%CORE_EXE%" "%ORIGINAL_EXE%" >nul
        ) else (
            if exist "%LAUNCHER_EXE%" (
                echo       Backing up photocraft.exe -^> photocraft_original.exe
                copy /Y "%LAUNCHER_EXE%" "%ORIGINAL_EXE%" >nul
            ) else (
                echo [ERROR] No PhotoCraft executable found in %PHOTO_DIR%
                pause
                exit /b 1
            )
        )
    )
)
if not exist "%ORIGINAL_EXE%" (
    echo [ERROR] Could not preserve the original PhotoCraft binary.
    pause
    exit /b 1
)

REM Ensure the core binary exists. If an older wrapper left only a shim at
REM photocraft.exe, restore the real binary from the preserved original.
if not exist "%CORE_EXE%" (
    echo       Restoring photocraft_core.exe from the preserved original...
    copy /Y "%ORIGINAL_EXE%" "%CORE_EXE%" >nul
    if errorlevel 1 (
        echo [ERROR] Could not restore photocraft_core.exe.
        pause
        exit /b 1
    )
)

REM Detect an existing wrapper at photocraft.exe. The real PhotoCraft binary
REM is ~170 MB; a wrapper is a few MB. Replace it cleanly.
set "WRAPPER_DETECTED=0"
if exist "%LAUNCHER_EXE%" (
    for %%F in ("%LAUNCHER_EXE%") do (
        if %%~zF LSS 50000000 set "WRAPPER_DETECTED=1"
    )
)
if "%WRAPPER_DETECTED%"=="1" (
    echo       Existing launcher shim detected; it will be replaced.
    del /Q "%LAUNCHER_EXE%" >nul 2>nul
    if exist "%LAUNCHER_EXE%" (
        echo [ERROR] Could not remove the old wrapper. Close PhotoCraft and retry.
        pause
        exit /b 1
    )
)

REM ----------------------------------------------------------------- 2. venv
echo [2/5] Checking the Python environment...
if not exist "%APP_DIR%\.venv\Scripts\python.exe" (
    echo       Creating virtual environment...
    where python >nul 2>nul
    if errorlevel 1 (
        echo [ERROR] Python not found on PATH. Install Python 3.10+ first.
        pause
        exit /b 1
    )
    python -m venv "%APP_DIR%\.venv"
    if errorlevel 1 (
        echo [ERROR] Could not create the virtual environment.
        pause
        exit /b 1
    )
)

set "PY=%APP_DIR%\.venv\Scripts\python.exe"
set "PYW=%APP_DIR%\.venv\Scripts\pythonw.exe"

echo       Installing runtime dependencies...
"%PY%" -m pip install --upgrade pip >nul 2>nul
"%PY%" -m pip install -r "%APP_DIR%\requirements.txt"
if errorlevel 1 (
    echo       Default index failed, retrying via mirror...
    "%PY%" -m pip install --index-url https://pypi.tuna.tsinghua.edu.cn/simple -r "%APP_DIR%\requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Could not install dependencies.
        pause
        exit /b 1
    )
)

REM ------------------------------------------------------------ 3. pyinstaller
echo [3/5] Installing PyInstaller...
"%PY%" -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    "%PY%" -m pip install pyinstaller
    if errorlevel 1 (
        echo       Default index failed, retrying via mirror...
        "%PY%" -m pip install --index-url https://pypi.tuna.tsinghua.edu.cn/simple pyinstaller
        if errorlevel 1 (
            echo [ERROR] Could not install PyInstaller.
            pause
            exit /b 1
        )
    )
)

REM ----------------------------------------------------------------- 4. build
echo [4/5] Building the launcher...
if exist "%APP_DIR%\.tmp" rmdir /S /Q "%APP_DIR%\.tmp" >nul 2>nul
mkdir "%APP_DIR%\.tmp" >nul 2>nul
if exist "%APP_DIR%\build" rmdir /S /Q "%APP_DIR%\build" >nul 2>nul
if exist "%APP_DIR%\dist" rmdir /S /Q "%APP_DIR%\dist" >nul 2>nul

set "ICON_ARG="
if exist "%APP_DIR%\app.ico" set "ICON_ARG=--icon %APP_DIR%\app.ico"

"%PY%" -m PyInstaller --onefile --noconsole --name photocraft --distpath "%APP_DIR%\dist" --workpath "%APP_DIR%\build" --specpath "%APP_DIR%\build" %ICON_ARG% "%APP_DIR%\launcher.py"
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)
if not exist "%APP_DIR%\dist\photocraft.exe" (
    echo [ERROR] Build produced no executable.
    pause
    exit /b 1
)

echo       Installing launcher -^> %LAUNCHER_EXE%
copy /Y "%APP_DIR%\dist\photocraft.exe" "%LAUNCHER_EXE%" >nul
if errorlevel 1 (
    echo [ERROR] Could not copy the launcher into the PhotoCraft folder.
    pause
    exit /b 1
)

REM ----------------------------------------------------------------- 5. verify
echo [5/5] Verifying...
"%PY%" -m py_compile "%APP_DIR%\launcher.py" "%APP_DIR%\ui.py" "%APP_DIR%\patch_manager.py" "%APP_DIR%\photocraft_client.py" "%APP_DIR%\clipboard_image.py" "%APP_DIR%\drop_zone.py" "%APP_DIR%\config.py" "%APP_DIR%\rtl.py" "%APP_DIR%\winwindow.py"
if errorlevel 1 (
    echo [WARN] Compilation verification failed.
)

echo       Core binary : %CORE_EXE%
echo       Original    : %ORIGINAL_EXE%
echo       Launcher    : %LAUNCHER_EXE%
echo       Python      : %PYW%
if not exist "%PYW%" (
    echo [WARN] venv pythonw.exe missing; launcher will fall back to system Python.
)

echo.
echo ============================================================
echo   Done.
echo.
echo   Launch PhotoCraft as you normally would. The Patch Bridge
echo   toolbar starts with it and closes when PhotoCraft closes.
echo   Diagnostics: %APP_DIR%\bridge.log
echo.
echo   To undo everything: run uninstall.bat
echo ============================================================
echo.
pause
endlocal
