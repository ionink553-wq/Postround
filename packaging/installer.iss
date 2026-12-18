; Inno Setup script for Postround. packaging\build_app.bat runs it after PyInstaller.
; Paths below are from this file's folder (packaging), so ".." is the project's top folder.
; Install Inno Setup 6 from https://jrsoftware.org/isinfo.php

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{B7E6C0D2-5A41-4F5E-9C0B-6E2D3F8A1C57}
AppName=Postround
AppVersion={#AppVersion}
AppPublisher=Postround
DefaultDirName={autopf}\Postround
DefaultGroupName=Postround
DisableProgramGroupPage=yes
OutputDir=..\installer
OutputBaseFilename=Postround-Setup-{#AppVersion}
SetupIconFile=..\assets\overlay_icon.ico
UninstallDisplayIcon={app}\Postround.exe
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\Postround\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; The app used to be called "CS2 Demo Overlay". An update keeps the same install folder, so
; remove the old program file and shortcuts (your demos and settings are not touched).
Type: files; Name: "{app}\CS2DemoOverlay.exe"
Type: files; Name: "{group}\CS2 Demo Overlay.lnk"
Type: files; Name: "{group}\Uninstall CS2 Demo Overlay.lnk"
Type: files; Name: "{autodesktop}\CS2 Demo Overlay.lnk"
Type: files; Name: "{userdesktop}\CS2 Demo Overlay.lnk"

[Icons]
Name: "{group}\Postround"; Filename: "{app}\Postround.exe"
Name: "{group}\Uninstall Postround"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Postround"; Filename: "{app}\Postround.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Postround.exe"; Description: "Start Postround"; Flags: nowait postinstall skipifsilent

; Your read demos and settings live in %LOCALAPPDATA%\Postround and are kept when the app
; is uninstalled, so reinstalling or updating never loses them.
