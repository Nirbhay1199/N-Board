; N board Windows installer (Inno Setup 6).
; Bundles NBoard.exe and the VB-Audio Virtual Cable driver.

#define MyAppName "N board"
#define MyAppVersion "1.0.1"
#define MyAppPublisher "N board"
#define MyAppExeName "NBoard.exe"
#define VBCableSetup "VBCABLE_Setup_x64.exe"

[Setup]
AppId={{A7B3C9E1-4F2D-4ABD-8A1C-0E5F6D7C8B9A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=NBoard-Setup
SetupIconFile=..\resources\icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "installvbcable"; Description: "Install &VB-Audio Virtual Cable driver (recommended)"; GroupDescription: "Components:"; Flags: checkedonce

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\driver\*"; DestDir: "{tmp}\vbcable"; Flags: ignoreversion recursesubdirs createallsubdirs deleteafterinstall; Tasks: installvbcable

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{tmp}\vbcable\{#VBCableSetup}"; StatusMsg: "Installing VB-Audio Virtual Cable..."; Tasks: installvbcable; Flags: waituntilterminated
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Messages]
SetupAppTitle=Setup - {#MyAppName}
SetupWindowTitle=Setup - {#MyAppName}

[Code]
function InitializeSetup(): Boolean;
begin
  Result := True;
end;
