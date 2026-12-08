#define AppName "Wolfram"
#define AppVersion "0.1.10"
#ifndef AppFiles
  #define AppFiles "..\dist\Wolfram"
#endif
#ifndef SetupOutput
  #define SetupOutput "..\dist\installer"
#endif

[Setup]
AppId={{AA6976B1-34FB-45CF-BCFB-BAC6593184DB}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Wolfram
DefaultGroupName=Wolfram
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#SetupOutput}
OutputBaseFilename=Wolfram-Setup-{#AppVersion}-x64
UninstallDisplayIcon={app}\Wolfram.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[InstallDelete]
; The frozen libraries belong to the application. User variants are stored outside this directory.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#AppFiles}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Icons]
Name: "{autoprograms}\Wolfram"; Filename: "{app}\Wolfram.exe"
Name: "{autodesktop}\Wolfram"; Filename: "{app}\Wolfram.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Wolfram.exe"; Description: "{cm:LaunchProgram,Wolfram}"; Flags: nowait postinstall skipifsilent
