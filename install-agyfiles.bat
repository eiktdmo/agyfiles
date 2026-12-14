@echo off
title AgyFiles One-Click Windows Installer
setlocal enabledelayedexpansion

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

REM Guard against UNC paths or running directly from inside an unextracted .zip
cd /d "%~dp0" || (
    echo [ERROR] Could not change directory to "%~dp0".
    echo If you are running from a network/UNC path or inside a .zip, extract to a local folder first.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

set "SCRIPT_DIR=%~dp0"
if "!SCRIPT_DIR:~-1!"=="\" set "SCRIPT_DIR=!SCRIPT_DIR:~0,-1!"

echo ========================================================
echo          AgyFiles One-Click Windows Installer
echo ========================================================
echo.

REM ------------------------------------------------------------------
REM 1. Detect Mode: Local Repo Mode vs. Standalone 1-File Web Mode
REM ------------------------------------------------------------------
set "INSTALL_DIR="
if exist "%~dp0Cargo.toml" (
    set "INSTALL_DIR=!SCRIPT_DIR!"
    echo [MODE] Local repository detected: "!INSTALL_DIR!"
) else (
    set "INSTALL_DIR=%USERPROFILE%\AgyFiles"
    echo [MODE] Standalone web installer mode.
    echo Target directory: "!INSTALL_DIR!"
    echo.

    if not exist "!INSTALL_DIR!" mkdir "!INSTALL_DIR!"
    set "ZIP_FILE=%TEMP%\agyfiles_main.zip"
    set "EXTRACT_TMP=%TEMP%\agyfiles_extract"

    echo Downloading latest AgyFiles from GitHub...
    set "REPO_URL=https://github.com/eiktdmo/agyfiles/archive/refs/heads/main.zip"
    set "DL_OK=0"
    where curl.exe >nul 2>&1
    if !errorlevel! equ 0 (
        curl.exe -fSL --progress-bar --connect-timeout 30 --retry 3 --retry-delay 2 -o "!ZIP_FILE!" "!REPO_URL!"
        if !errorlevel! equ 0 set "DL_OK=1"
    )
    if "!DL_OK!"=="0" (
        echo Trying PowerShell download fallback...
        powershell -NoProfile -ExecutionPolicy Bypass -Command ^
            "$ProgressPreference = 'SilentlyContinue'; " ^
            "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; " ^
            "Invoke-WebRequest -Uri $env:REPO_URL -OutFile $env:ZIP_FILE -UseBasicParsing"
        if !errorlevel! equ 0 set "DL_OK=1"
    )
    if "!DL_OK!"=="0" (
        echo.
        echo [ERROR] Failed to download AgyFiles from GitHub.
        echo Please check your internet connection and try again.
        if "%NO_PAUSE%"=="0" pause
        exit /b 1
    )

    if exist "!EXTRACT_TMP!" rmdir /s /q "!EXTRACT_TMP!"
    mkdir "!EXTRACT_TMP!" >nul 2>&1
    echo Extracting archive...
    set "EXT_OK=0"
    where tar.exe >nul 2>&1
    if !errorlevel! equ 0 (
        tar.exe -xf "!ZIP_FILE!" -C "!EXTRACT_TMP!" >nul 2>&1
        if !errorlevel! equ 0 set "EXT_OK=1"
    )
    if "!EXT_OK!"=="0" (
        powershell -NoProfile -ExecutionPolicy Bypass -Command ^
            "$ProgressPreference = 'SilentlyContinue'; " ^
            "Expand-Archive -Path $env:ZIP_FILE -DestinationPath $env:EXTRACT_TMP -Force"
        if !errorlevel! equ 0 set "EXT_OK=1"
    )
    if "!EXT_OK!"=="0" (
        echo.
        echo [ERROR] Failed to extract "!ZIP_FILE!".
        if "%NO_PAUSE%"=="0" pause
        exit /b 1
    )

    if exist "!EXTRACT_TMP!\agyfiles-main\Cargo.toml" (
        robocopy "!EXTRACT_TMP!\agyfiles-main" "!INSTALL_DIR!" /E /XD target .git .venv-ci /NFL /NDL /NJH /NJS /NC /NS /NP >nul
        if !errorlevel! geq 8 (
            echo [ERROR] Failed to copy extracted files to "!INSTALL_DIR!".
            if "%NO_PAUSE%"=="0" pause
            exit /b 1
        )
    ) else (
        echo [ERROR] Unexpected archive layout in downloaded zip.
        if "%NO_PAUSE%"=="0" pause
        exit /b 1
    )

    del /f /q "!ZIP_FILE!" >nul 2>&1
    rmdir /s /q "!EXTRACT_TMP!" >nul 2>&1
    echo [OK] Source downloaded to "!INSTALL_DIR!".
)

cd /d "!INSTALL_DIR!" || (
    echo [ERROR] Could not enter "!INSTALL_DIR!".
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)
echo.

REM ------------------------------------------------------------------
REM 2. Ensure Rust/Cargo and uv (auto-install via winget if missing)
REM ------------------------------------------------------------------
if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
where cargo >nul 2>&1
if !errorlevel! neq 0 (
    echo [NOTICE] Rust/Cargo was not detected on your system.
    where winget >nul 2>&1
    if !errorlevel! equ 0 (
        echo Attempting automatic installation of Rustup via winget...
        winget install -e --id Rustlang.Rustup --source winget --accept-source-agreements --accept-package-agreements
        if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
    )
)
where cargo >nul 2>&1
if !errorlevel! neq 0 (
    echo [ERROR] Rust/Cargo is required to build AgyFiles.
    echo Please install Rust from https://rustup.rs/ and the Visual C++ Build Tools, then re-run this installer.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

where uv >nul 2>&1
if !errorlevel! neq 0 (
    where winget >nul 2>&1
    if !errorlevel! equ 0 (
        echo [NOTICE] Installing uv for standalone PyQt6 runtime...
        winget install -e --id astral-sh.uv --source winget --scope user --accept-source-agreements --accept-package-agreements >nul 2>&1
        if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
    )
)

REM ------------------------------------------------------------------
REM 3. Run install.ps1 with ExecutionPolicy Bypass
REM ------------------------------------------------------------------
echo Building and installing AgyFiles...
powershell -NoProfile -ExecutionPolicy Bypass -File "!INSTALL_DIR!\install.ps1"
if !errorlevel! neq 0 (
    echo.
    echo [ERROR] AgyFiles installation failed.
    echo If PyQt6 or Rust DLLs failed to load, install the Microsoft Visual C++ Redistributable:
    echo   https://aka.ms/vs/17/release/vc_redist.x64.exe
    echo.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo.
echo ========================================================
echo   Installation Complete! You can now launch "AgyFiles"
echo   from your Desktop, Start Menu, or terminal ("agyfiles").
echo ========================================================
echo.
if "%NO_PAUSE%"=="0" pause
exit /b 0
