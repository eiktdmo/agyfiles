param(
    [switch]$Uninstall,
    [switch]$SkipUv
)
$ErrorActionPreference = "Stop"

$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\AgyApps\AgyFiles"
$BinDir = Join-Path $env:LOCALAPPDATA "Programs\AgyApps\bin"
$RustExeDst = Join-Path $InstallRoot "bin\agyfiles.exe"
$CmdLauncher = Join-Path $BinDir "agyfiles.cmd"
$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\AgyFiles.lnk"

if ($Uninstall) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $InstallRoot
    Remove-Item -Force -ErrorAction SilentlyContinue $CmdLauncher, $StartMenu
    Write-Host "Uninstalled AgyFiles."
    exit 0
}

Set-Location $AppDir
cargo build --release

New-Item -ItemType Directory -Force -Path (Join-Path $InstallRoot "bin"), (Join-Path $InstallRoot "qt_ui"), (Join-Path $InstallRoot "assets"), $BinDir | Out-Null
Copy-Item -Force (Join-Path $AppDir "target\release\agyfiles.exe") $RustExeDst
Get-ChildItem (Join-Path $AppDir "qt_ui\*.py") | Where-Object { $_.Name -notlike "test_*" } | ForEach-Object {
    Copy-Item -Force $_.FullName (Join-Path $InstallRoot "qt_ui\$($_.Name)")
}
Copy-Item -Force (Join-Path $AppDir "assets\icon-256.png") (Join-Path $InstallRoot "assets\icon-256.png")
if (Test-Path (Join-Path $AppDir "assets\icon-64.png")) {
    Copy-Item -Force (Join-Path $AppDir "assets\icon-64.png") (Join-Path $InstallRoot "assets\icon-64.png")
}

$PyEnvDir = Join-Path $InstallRoot "python-env"
if (-not $SkipUv -and (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Provisioning standalone uv Python + PyQt6 runtime..."
    uv venv --python 3.12 $PyEnvDir
    uv pip install --python (Join-Path $PyEnvDir "Scripts\python.exe") PyQt6
}

$LauncherContent = @"
@echo off
setlocal
set "AGYFILES_BIN=$RustExeDst"
if /i "%~1"=="--egui" goto :run_egui
if "%~1"=="--worker" (
    "$RustExeDst" %*
    exit /b %ERRORLEVEL%
)
if "%~1"=="--print-last-dir" (
    "$RustExeDst" %*
    exit /b %ERRORLEVEL%
)
set "ARG1=%~1"
if defined ARG1 if "%ARG1:~0,15%"=="--last-dir-path" (
    "$RustExeDst" %*
    exit /b %ERRORLEVEL%
)
if exist "$PyEnvDir\Scripts\pythonw.exe" (
    start "" "$PyEnvDir\Scripts\pythonw.exe" "$InstallRoot\qt_ui\agyfiles_qt.py" %*
    exit /b 0
)
if exist "$PyEnvDir\Scripts\python.exe" (
    "$PyEnvDir\Scripts\python.exe" "$InstallRoot\qt_ui\agyfiles_qt.py" %*
    exit /b %ERRORLEVEL%
)
where py >nul 2>&1 && (
    py -3 -c "import PyQt6" >nul 2>&1 && (
        py -3 "$InstallRoot\qt_ui\agyfiles_qt.py" %*
        exit /b %ERRORLEVEL%
    )
)
"$RustExeDst" %*
exit /b %ERRORLEVEL%

:run_egui
shift
set "EGUI_ARGS="
:egui_loop
if "%~1"=="" goto :egui_exec
set "EGUI_ARGS=%EGUI_ARGS% %1"
shift
goto :egui_loop
:egui_exec
"$RustExeDst" %EGUI_ARGS%
exit /b %ERRORLEVEL%
"@
Set-Content -Path $CmdLauncher -Value $LauncherContent -Encoding ASCII

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $UserPath) { $UserPath = "" }
if (($UserPath -split ";") -notcontains $BinDir) {
    $NewPath = if ($UserPath) { "$UserPath;$BinDir" } else { $BinDir }
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
}

$Wsh = New-Object -ComObject WScript.Shell
$Shortcut = $Wsh.CreateShortcut($StartMenu)
$Shortcut.TargetPath = $CmdLauncher
$Shortcut.WorkingDirectory = $InstallRoot
$Shortcut.WindowStyle = 7
$Shortcut.Save()

Write-Host "Installed AgyFiles to $InstallRoot and registered $CmdLauncher + Start Menu shortcut."
