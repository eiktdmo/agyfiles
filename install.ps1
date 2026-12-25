param(
    [switch]$Uninstall,
    [switch]$SkipUv,
    [switch]$WithEgui
)
$ErrorActionPreference = "Stop"

$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\AgyApps\AgyFiles"
$BinDir = Join-Path $env:LOCALAPPDATA "Programs\AgyApps\bin"
$RustExeDst = Join-Path $InstallRoot "bin\agyfiles.exe"
$CmdLauncher = Join-Path $BinDir "agyfiles.cmd"
$StartMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "AgyFiles.lnk"
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "AgyFiles.lnk"

if ($Uninstall) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $InstallRoot
    Remove-Item -Force -ErrorAction SilentlyContinue $CmdLauncher, $StartMenu, $DesktopShortcut
    Write-Host "Uninstalled AgyFiles."
    exit 0
}

if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    $CargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
    if (Test-Path (Join-Path $CargoBin "cargo.exe")) {
        $env:PATH = "$CargoBin;$env:PATH"
    } else {
        throw "Rust/Cargo is required to build AgyFiles from source. Install via 'winget install -e --id Rustlang.Rustup' or https://rustup.rs/."
    }
}

Set-Location $AppDir
$HasPythonRuntime = (-not $SkipUv) -and (
    (Get-Command uv -ErrorAction SilentlyContinue) -or
    (Get-Command py -ErrorAction SilentlyContinue) -or
    (Get-Command python -ErrorAction SilentlyContinue)
)
if ($WithEgui -or (-not $HasPythonRuntime)) {
    cargo build --release --features egui-ui
} else {
    cargo build --release
}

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
if (-not $SkipUv) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        Write-Host "Provisioning standalone uv Python + PyQt6 runtime..."
        uv venv --python 3.12 $PyEnvDir
        uv pip install --python (Join-Path $PyEnvDir "Scripts\python.exe") PyQt6
    } else {
        $PyCmd = $null
        foreach ($cand in @("py", "python")) {
            if (Get-Command $cand -ErrorAction SilentlyContinue) {
                $PyCmd = $cand
                break
            }
        }
        if ($PyCmd) {
            Write-Host "Provisioning Python + PyQt6 runtime via $PyCmd..."
            if ($PyCmd -eq "py") { & py -3 -m venv $PyEnvDir } else { & python -m venv $PyEnvDir }
            & (Join-Path $PyEnvDir "Scripts\python.exe") -m pip install --disable-pip-version-check --retries 3 --timeout 30 PyQt6
        } else {
            Write-Host "[NOTICE] Neither uv nor Python found; AgyFiles will launch using the native Rust fallback UI."
        }
    }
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
foreach ($LnkPath in @($StartMenu, $DesktopShortcut)) {
    if ($LnkPath) {
        $Shortcut = $Wsh.CreateShortcut($LnkPath)
        $Shortcut.TargetPath = $CmdLauncher
        $Shortcut.WorkingDirectory = $InstallRoot
        $Shortcut.Description = "AgyFiles Fast Native File Manager"
        $Shortcut.WindowStyle = 7
        $Shortcut.Save()
    }
}

Write-Host "Installed AgyFiles to $InstallRoot and registered $CmdLauncher + Start Menu & Desktop shortcuts."
