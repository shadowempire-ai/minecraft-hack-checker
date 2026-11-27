#define AppName "Minecraft Hack Checker"
#define AppVersion "1.0.1"

[Setup]
AppId={{A1C74E32-608B-4F47-A186-0B9BC7A5A04E}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=ZYRO MC
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\Minecraft Hack Checker.exe
OutputDir=dist\installer
OutputBaseFilename=Minecraft-Hack-Checker-Setup
SetupLogging=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "dist\Minecraft Hack Checker.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Minecraft Hack Checker.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Minecraft Hack Checker.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Minecraft Hack Checker.exe"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
