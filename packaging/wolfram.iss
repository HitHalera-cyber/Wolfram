#define AppName "Q.cold"
#define AppVersion "0.1.32"
#ifndef AppFiles
  #define AppFiles "..\dist\Q.cold"
#endif
#ifndef SetupOutput
  #define SetupOutput "..\dist\installer"
#endif

[Setup]
AppId={{AA6976B1-34FB-45CF-BCFB-BAC6593184DB}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Q.cold
DefaultGroupName=Q.cold
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#SetupOutput}
OutputBaseFilename=Q.cold-Setup-{#AppVersion}-x64
UninstallDisplayIcon={app}\Q.cold.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=horizon.ico

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[InstallDelete]
; The frozen libraries belong to the application. User variants are stored outside this directory.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\word-layout"
Type: files; Name: "{app}\Wolfram.exe"
Type: files; Name: "{autoprograms}\Wolfram.lnk"
Type: files; Name: "{autodesktop}\Wolfram.lnk"

[Files]
Source: "{#AppFiles}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

#ifdef WordLayoutFiles
Source: "{#WordLayoutFiles}\*"; DestDir: "{app}\word-layout"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Icons]
Name: "{autoprograms}\Q.cold"; Filename: "{app}\Q.cold.exe"
Name: "{autodesktop}\Q.cold"; Filename: "{app}\Q.cold.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Q.cold.exe"; Description: "{cm:LaunchProgram,Q.cold}"; Flags: nowait postinstall skipifsilent
