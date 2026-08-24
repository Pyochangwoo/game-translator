#ifndef SourceRoot
  #error SourceRoot must point to a verified standalone staging directory.
#endif
#ifndef OutputRoot
  #error OutputRoot must point to the installer output directory.
#endif
#ifndef AppVersion
  #error AppVersion must be provided by the build script.
#endif
#ifndef Sku
  #error Sku must be provided by the build script.
#endif

[Setup]
AppId={{6E7A8A78-92C1-4E32-9DE6-407458BF1A31}
AppName=Game Translator
AppVersion={#AppVersion}
AppPublisher=Game Translator
DefaultDirName={localappdata}\Programs\Game Translator
DefaultGroupName=Game Translator
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=yes
OutputDir={#OutputRoot}
OutputBaseFilename=GameTranslator-{#AppVersion}-windows-x64-{#Sku}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
Uninstallable=yes
UninstallDisplayIcon={app}\GameTranslator.exe
UninstallFilesDir={localappdata}\Programs\Game Translator Uninstall
UsePreviousAppDir=no
UsePreviousTasks=yes
CloseApplications=yes
RestartApplications=no
RestartIfNeededByRun=no
SetupLogging=yes
#ifdef SignedBuild
SignTool=phase18
SignedUninstaller=yes
#else
SignedUninstaller=no
#endif

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "{#SourceRoot}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Game Translator"; Filename: "{app}\GameTranslator.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Game Translator"; Filename: "{app}\GameTranslator.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\GameTranslator.exe"; Description: "Launch Game Translator"; Flags: nowait postinstall skipifsilent

[Code]
function IsExpectedInstallRoot(): Boolean;
var
  ActualRoot: String;
  ExpectedRoot: String;
begin
  ActualRoot := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));
  ExpectedRoot := RemoveBackslashUnlessRoot(
    ExpandConstant('{localappdata}\Programs\Game Translator')
  );
  Result := CompareText(ActualRoot, ExpectedRoot) = 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if not IsExpectedInstallRoot() then
    Result := 'The install directory must remain the fixed per-user Programs path.'
  else if DirExists(ExpandConstant('{app}')) then
    Result := 'In-place upgrade is blocked until the safe N-1 upgrade Gate exists. ' +
      'Uninstall the current app first; user data is preserved separately.'
  else
    Result := '';
end;
