; Inno Setup recipe. Built by packaging/build.ps1, which passes AppVersion.
; Installs for the current user only, so it needs no admin rights. Vaults and ~/.notes-capture are never touched.
#ifndef AppVersion
  #error Run packaging/build.ps1
#endif
#ifndef Instance
  #define Instance "NotesCapture"
#endif
#ifndef AppName
  #define AppName "Notes Capture"
#endif

[Setup]
AppId={#Instance}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\build\installer
OutputBaseFilename={#Instance}Setup-{#AppVersion}
SetupIconFile=..\build\NotesCapture.ico
UninstallDisplayIcon={app}\NotesCapture.exe
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=no

[Tasks]
Name: desktopicon; Description: "Add a desktop shortcut"; Flags: unchecked

[InstallDelete]
; Files of the earlier version that the new one no longer has.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\build\dist\NotesCapture\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\NotesCapture.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\NotesCapture.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\NotesCapture.exe"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

{ Asks a running copy to quit. A capture in progress continues at the next start. }
function AppClosed(): Boolean;
var
  Exe: String;
  Code, I: Integer;
begin
  Exe := ExpandConstant('{app}\NotesCapture.exe');
  if CheckForMutexes('Local\{#Instance}App') and FileExists(Exe) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  for I := 1 to 60 do
  begin
    if not CheckForMutexes('Local\{#Instance}App') then
      break;
    if not FileExists(Exe) then
      break;
    Sleep(250);
  end;
  Result := not CheckForMutexes('Local\{#Instance}App');
  if Result then
    Sleep(1000);  { let Windows let go of its files }
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not AppClosed() then
    Result := '{#AppName} is running. Right-click its purple icon next to the clock, choose Quit, then try again.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := AppClosed();
  if not Result then
    SuppressibleMsgBox('{#AppName} is running. Right-click its purple icon next to the clock, choose Quit, then try again.',
      mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Command: String;
begin
  { Only this copy's start with Windows entry; the project folder may have its own. }
  if (CurUninstallStep = usUninstall) and RegQueryStringValue(HKCU, RunKey, 'NotesCapture', Command) then
    if Pos(Lowercase(ExpandConstant('{app}\NotesCapture.exe')), Lowercase(Command)) > 0 then
      RegDeleteValue(HKCU, RunKey, 'NotesCapture');
end;
