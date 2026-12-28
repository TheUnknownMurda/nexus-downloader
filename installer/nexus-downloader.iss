; Installer of Nexus Downloader, made by build.py (which passes Version and Source).
; Installs for the current user only: no administrator rights needed.
#define Name "Nexus Downloader"
; Its name in version 1.0.0, which this replaces (same AppId).
#define OldName "Nexus Mocodo"

[Setup]
AppId={{7B0E5B0C-6E3B-4C0B-9E0B-5B8D3C1F6A42}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=TheUnknownMurda
AppPublisherURL=https://github.com/TheUnknownMurda/nexus-downloader
VersionInfoVersion={#Version}
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#Name}
DisableProgramGroupPage=yes
DisableDirPage=auto
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern dynamic
SetupIconFile=..\nexus_downloader.ico
UninstallDisplayIcon={app}\{#Name}.exe
; Held by the application while it runs: the installer then asks to close it.
AppMutex={#Name},{#OldName}
Compression=lzma2/max
SolidCompression=yes
OutputDir=..\dist
OutputBaseFilename=NexusDownloader-Setup-{#Version}

[Languages]
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Files of a previous version that this one may not have any more.
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\{#OldName}.exe"
Type: files; Name: "{app}\licenses\{#OldName}.txt"
Type: files; Name: "{autoprograms}\{#OldName}.lnk"
Type: files; Name: "{autodesktop}\{#OldName}.lnk"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Name}.exe"; AppUserModelID: "NexusDownloader"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\{#Name}.exe"; AppUserModelID: "NexusDownloader"; Tasks: desktopicon

[Run]
Filename: "{app}\{#Name}.exe"; Description: "{cm:LaunchProgram,{#Name}}"; Flags: nowait postinstall skipifsilent

[Code]
{ The settings and the Nexus session are kept, unless the user says otherwise. Downloads are never touched. }
procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Data: String;
begin
  Data := ExpandConstant('{localappdata}\{#Name}');
  if (Step = usPostUninstall) and DirExists(Data) and not UninstallSilent then
    if MsgBox('Supprimer aussi vos réglages et votre session Nexus Mods de cet ordinateur ?' + #13#10 +
              'Les mods téléchargés restent dans tous les cas.', mbConfirmation, MB_YESNO) = IDYES then
      DelTree(Data, True, True, True);
end;
