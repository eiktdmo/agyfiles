; Inno Setup Script for AgyFiles (Rust Engine + Qt6 Frontend + Bundled uv Python Runtime)
#define MyAppName "AgyFiles"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "AgyApps"
#define MyAppURL "https://github.com/eiktdmo/agyfiles"
#define MyAppExeName "agyfiles.exe"
#define MyAppLauncher "agyfiles.cmd"

[Setup]
AppId={{6D2B1B91-3D5C-4D4B-A1E7-4F82A6B19C02}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
LicenseFile=..\..\README.md
OutputDir=..\..\dist
OutputBaseFilename=AgyFiles-{#MyAppVersion}-windows-x64-setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "addtopath"; Description: "Add AgyFiles to user PATH"; GroupDescription: "System Integration"

[Files]
Source: "..\..\target\release\{#MyAppExeName}"; DestDir: "{app}\bin"; Flags: ignoreversion
Source: "..\..\qt_ui\agyfiles_qt.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\agy_ipc.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\dialogs_extra.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\hotkeys.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\native_style.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\pty_terminal.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\quick_look.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\rust_bridge.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\superpowers.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\qt_ui\views.py"; DestDir: "{app}\qt_ui"; Flags: ignoreversion
Source: "..\..\assets\icon-256.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\..\assets\icon-64.png"; DestDir: "{app}\assets"; Flags: ignoreversion
; Optional bundled uv standalone Python + PyQt6 runtime staged in dist\win-python-env by CI
Source: "..\..\dist\win-python-env\*"; DestDir: "{app}\python-env"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppLauncher}"; WorkingDir: "{app}"; Flags: runminimized
Name: "{group}\{#MyAppName} (egui Fallback)"; Filename: "{app}\bin\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppLauncher}"; Tasks: desktopicon; Flags: runminimized

[Code]
function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Param) + ';', ';' + Uppercase(OrigPath) + ';') = 0;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  LauncherPath: String;
  Lines: TArrayOfString;
begin
  if CurStep = ssPostInstall then
  begin
    LauncherPath := ExpandConstant('{app}\{#MyAppLauncher}');
    SetArrayLength(Lines, 25);
    Lines[0] := '@echo off';
    Lines[1] := 'setlocal';
    Lines[2] := 'set "APP_ROOT=%~dp0"';
    Lines[3] := 'set "AGYFILES_BIN=%APP_ROOT%bin\agyfiles.exe"';
    Lines[4] := 'if /i "%~1"=="--egui" goto :run_egui';
    Lines[5] := 'if "%~1"=="--worker" ( "%AGYFILES_BIN%" %* & exit /b %ERRORLEVEL% )';
    Lines[6] := 'if "%~1"=="--print-last-dir" ( "%AGYFILES_BIN%" %* & exit /b %ERRORLEVEL% )';
    Lines[7] := 'set "ARG1=%~1"';
    Lines[8] := 'if defined ARG1 if "%ARG1:~0,15%"=="--last-dir-path" ( "%AGYFILES_BIN%" %* & exit /b %ERRORLEVEL% )';
    Lines[9] := 'if exist "%APP_ROOT%python-env\Scripts\pythonw.exe" ( start "" "%APP_ROOT%python-env\Scripts\pythonw.exe" "%APP_ROOT%qt_ui\agyfiles_qt.py" %* & exit /b 0 )';
    Lines[10] := 'if exist "%APP_ROOT%python-env\Scripts\python.exe" ( "%APP_ROOT%python-env\Scripts\python.exe" "%APP_ROOT%qt_ui\agyfiles_qt.py" %* & exit /b %ERRORLEVEL% )';
    Lines[11] := 'where py >nul 2>&1 && ( py -3 -c "import PyQt6" >nul 2>&1 && ( py -3 "%APP_ROOT%qt_ui\agyfiles_qt.py" %* & exit /b %ERRORLEVEL% ) )';
    Lines[12] := '"%AGYFILES_BIN%" %*';
    Lines[13] := 'exit /b %ERRORLEVEL%';
    Lines[14] := ':run_egui';
    Lines[15] := 'shift';
    Lines[16] := 'set "EGUI_ARGS="';
    Lines[17] := ':egui_loop';
    Lines[18] := 'if "%~1"=="" goto :egui_exec';
    Lines[19] := 'set "EGUI_ARGS=%EGUI_ARGS% %1"';
    Lines[20] := 'shift';
    Lines[21] := 'goto :egui_loop';
    Lines[22] := ':egui_exec';
    Lines[23] := '"%AGYFILES_BIN%" %EGUI_ARGS%';
    Lines[24] := 'exit /b %ERRORLEVEL%';
    SaveStringsToFile(LauncherPath, Lines, False);
  end;
end;

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Tasks: addtopath; Check: NeedsAddPath(ExpandConstant('{app}'))

[Run]
Filename: "{app}\{#MyAppLauncher}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent shellexec
