[Setup]
AppId={{8E9B3F4A-7C2D-4F1E-9A6B-5D4C3E2F1A0B}
AppName=AI Mic Noise Canceller
AppVersion=2.0.0
DefaultDirName={localappdata}\Programs\AIMicNoiseCanceller
DefaultGroupName=AI Mic Noise Canceller
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=AIMicNoiseCanceller_Setup
SetupIconFile=app_icon.ico
UninstallDisplayIcon={app}\AIMicNoiseCanceller.exe
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
AppMutex=AIMicNoiseCanceller_SingleInstance_Mutex
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\AIMicNoiseCanceller\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\AI Mic Noise Canceller"; Filename: "{app}\AIMicNoiseCanceller.exe"
Name: "{group}\Uninstall AI Mic Noise Canceller"; Filename: "{uninstallexe}"
Name: "{autodesktop}\AI Mic Noise Canceller"; Filename: "{app}\AIMicNoiseCanceller.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AIMicNoiseCanceller.exe"; Description: "Launch AI Mic Noise Canceller"; Flags: nowait postinstall skipifsilent
