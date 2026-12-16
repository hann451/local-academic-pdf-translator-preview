; PaperBridge Local - Inno Setup 6 Installer Script (Unsigned Preview)
; Build via: iscc.exe /DMyAppVersion=0.1.0 /DPayloadDir=..\dist\payload /DOutputDir=..\dist packaging\PaperBridgeLocal.iss

#ifndef MyAppName
  #define MyAppName "PaperBridge Local"
#endif
#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif
#ifndef MyAppPublisher
  #define MyAppPublisher "hann451"
#endif
#ifndef MyAppURL
  #define MyAppURL "https://github.com/hann451/local-academic-pdf-translator-preview"
#endif
#ifndef PayloadDir
  #define PayloadDir "..\dist\payload"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{8E6B3C7A-9F2E-4C1A-9D5B-7E4A2C8F1D30}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\PaperBridge Local
DefaultGroupName=PaperBridge Local
AllowNoIcons=yes
LicenseFile=..\LICENSE
InfoBeforeFile=installer_notice_ja.txt
OutputDir={#OutputDir}
OutputBaseFilename=PaperBridgeLocal-Setup-{#MyAppVersion}-win-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\python\pythonw.exe

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-B ""{app}\pb_launcher\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 21; Comment: "PaperBridge Local を起動 (127.0.0.1)"
Name: "{group}\{#MyAppName} (CPU モード)"; Filename: "{app}\python\pythonw.exe"; Parameters: "-B ""{app}\pb_launcher\launcher.pyw"" --cpu"; WorkingDir: "{app}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 21; Comment: "CPU 専用モード (-ngl 0) で起動"
Name: "{group}\翻訳モデルの選択・ダウンロード"; Filename: "{app}\python\pythonw.exe"; Parameters: "-B ""{app}\pb_launcher\launcher.pyw"" --setup-model"; WorkingDir: "{app}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 13; Comment: "PLaMo GGUF モデルの取得・ライセンス確認・保存先設定"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-B ""{app}\pb_launcher\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 21; Tasks: desktopicon; Comment: "PaperBridge Local を起動"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-B ""{app}\pb_launcher\launcher.pyw"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
