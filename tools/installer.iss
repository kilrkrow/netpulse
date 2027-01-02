; Inno Setup script for the NetPulse installer. Built by tools\release.ps1, or by hand:
;   ISCC /DAppVersion=1.4.5 /DSourceDir=..\release\NetPulse tools\installer.iss
;
; Per user, no administrator prompt. Installs over an unzipped copy in the same folder. Settings and history live in
; %LOCALAPPDATA%\NetPulse and are never touched, by install or uninstall.
;
; The names below can be overridden with /D so a test install cannot touch a real one.

#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z
#endif
#ifndef SourceDir
  #define SourceDir "..\release\NetPulse"
#endif
#ifndef AppTitle
  #define AppTitle "NetPulse"
#endif
#ifndef AppGuid
  #define AppGuid "7DC914B2-8F9C-4189-ABA7-5AD9BBB9873E"
#endif
#ifndef ProcessName
  #define ProcessName "NetPulse.exe"
#endif
; RunKey and AppTitle (value and shortcut name) match core/rc/autostart.py, so the switches in the app keep working
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"

[Setup]
AppId={{{#AppGuid}}
AppName={#AppTitle}
AppVersion={#AppVersion}
AppVerName={#AppTitle} {#AppVersion}
AppPublisher=kilrkrow
AppPublisherURL=https://github.com/kilrkrow/netpulse
DefaultDirName={localappdata}\Programs\{#AppTitle}
DirExistsWarning=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release
OutputBaseFilename={#AppTitle}-{#AppVersion}-setup
SetupIconFile=..\assets\appicon.ico
UninstallDisplayIcon={app}\NetPulse.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; PrepareToInstall closes NetPulse itself: closing its window only hides it in the tray
CloseApplications=no
; The startup box follows the current Run entry (two tasks, one shown), not the choice made last time
UsePreviousTasks=no

[Tasks]
Name: "startup"; Description: "Start with Windows, hidden in the tray"; Check: HadStartup
Name: "startupnew"; Description: "Start with Windows, hidden in the tray"; Flags: unchecked; Check: not HadStartup
Name: "desktopicon"; Description: "Add a desktop shortcut"; Flags: unchecked

[InstallDelete]
; Drop libraries an older version bundled; only where a NetPulse already is
Type: filesandordirs; Name: "{app}\_internal"; Check: HasOldCopy

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\{#AppTitle}"; Filename: "{app}\NetPulse.exe"; AppUserModelID: "kilrkrow.NetPulse"
Name: "{userdesktop}\{#AppTitle}"; Filename: "{app}\NetPulse.exe"; AppUserModelID: "kilrkrow.NetPulse"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "{#RunKey}"; ValueType: string; ValueName: "{#AppTitle}"; ValueData: """{app}\NetPulse.exe"" --background"; Tasks: startup startupnew

[Run]
Filename: "{app}\NetPulse.exe"; Description: "Start {#AppTitle}"; Flags: nowait postinstall skipifsilent

[Code]
var
  StartupAtStart: Boolean;

function InitializeSetup: Boolean;
begin
  StartupAtStart := RegValueExists(HKCU, '{#RunKey}', '{#AppTitle}');
  Result := True;
end;

function HadStartup: Boolean;
begin
  Result := StartupAtStart;
end;

function HasOldCopy: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\NetPulse.exe'));
end;

function AppRunning: Boolean;
var
  Locator, Service, Found: Variant;
begin
  Locator := CreateOleObject('WbemScripting.SWbemLocator');
  Service := Locator.ConnectServer('.', 'root\CIMV2');
  Found := Service.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE Name = "{#ProcessName}"');
  Result := Found.Count > 0;
end;

{ Closes every running copy, wherever it was started from. False when one is left, as a copy run as administrator is. }
function CloseApp: Boolean;
var
  Code, I: Integer;
begin
  Result := not AppRunning;
  if Result then
    Exit;
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /im "{#ProcessName}"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  for I := 1 to 10 do
  begin
    Result := not AppRunning;
    if Result then
      Exit;
    Sleep(300);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not CloseApp then
    Result := '{#AppTitle} is still running and could not be closed, probably because it was started as administrator.' + #13#10#13#10 +
      'Right-click its tray icon, choose Exit, then run this setup again.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not WizardIsTaskSelected('startup startupnew') then
    RegDeleteValue(HKCU, '{#RunKey}', '{#AppTitle}');
end;

function InitializeUninstall: Boolean;
begin
  Result := CloseApp;
  if not Result then
    SuppressibleMsgBox('{#AppTitle} is still running. Right-click its tray icon, choose Exit, then uninstall again.',
      mbError, MB_OK, IDOK);
end;

{ The startup entry may have been added from inside the app, or point at another copy: remove it only if it is ours. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Value: String;
begin
  if (CurUninstallStep = usUninstall) and RegQueryStringValue(HKCU, '{#RunKey}', '{#AppTitle}', Value) then
    if Pos(Lowercase(ExpandConstant('{app}\NetPulse.exe')), Lowercase(Value)) > 0 then
      RegDeleteValue(HKCU, '{#RunKey}', '{#AppTitle}');
end;
