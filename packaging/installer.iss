; Inno Setup 6 Installer Script for TryDeepSeekFastComputerUse (UTF-8 with BOM)
; Builds a single self-contained Chinese Windows Setup.exe (~55-65 MB with LZMA2).
; Usage: iscc.exe /DMyAppVersion=0.1.0 packaging\installer.iss

#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif

#define MyAppName "TryDeepSeekFastComputerUse"
#define MyAppPublisher "TryDeepSeekFastComputerUse"
#define MyAppExeName "TryDeepSeekFastComputerUse.exe"
#define MyAppMutex "Local\TryDeepSeekFastComputerUse_SingleInstance_v1"

[Setup]
AppId={{8C9E5A31-7D42-4B8F-9A1E-3F2B6C4D8E90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Non-admin per-user install by default (installs to %LOCALAPPDATA%\Programs\..., no UAC prompt!)
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename={#MyAppName}-Setup-{#MyAppVersion}-win64
SetupIconFile=app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
; Gracefully detect and close tray-resident instance before upgrading or uninstalling
AppMutex={#MyAppMutex}
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} 安装程序

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Full PyInstaller --onedir bundle (verified secret-free, zero .env / data/)
Source: "..\dist\TryDeepSeekFastComputerUse\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: ".env,data\*"
; Installed-edition marker -> routes .env & data/ to %LOCALAPPDATA%\TryDeepSeekFastComputerUse so upgrades preserve user keys & traces
Source: "installed.marker"; DestDir: "{app}"; DestName: ".installed"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{autoprograms}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: String;
  PromptText: String;
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent) then
  begin
    UserDataDir := ExpandConstant('{localappdata}\{#MyAppName}');
    if DirExists(UserDataDir) then
    begin
      PromptText := FmtMessage(CustomMessage('KeepOrRemoveUserData'), [UserDataDir]);
      if MsgBox(PromptText, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(UserDataDir, True, True, True);
      end;
    end;
  end;
end;
