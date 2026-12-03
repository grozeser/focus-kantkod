#ifndef BuildDir
  #error BuildDir is required
#endif
#ifndef AppVersion
  #error AppVersion is required
#endif

[Setup]
#ifdef ProbeBuild
AppId={{1C929E50-1BD1-4781-ADD1-96B054F9EA73}
AppName=Focus API Preview
DefaultDirName={localappdata}\Programs\Focus API Preview
UninstallDisplayName=Focus API Preview
CreateUninstallRegKey=RegisterPreview
#elif defined(VisionPreviewBuild)
AppId={{04C7548E-17B0-4498-8274-FCCD0996CC5E}
AppName=Focus Vision Preview
DefaultDirName={localappdata}\Programs\Focus Vision Preview
UninstallDisplayName=Focus Vision Preview
CreateUninstallRegKey=RegisterPreview
#else
AppId={{5914A91A-CCB6-430C-8C3B-EE18C7B26AAE}
AppName=Focus
DefaultDirName={localappdata}\Programs\Focus
#endif

AppVersion={#AppVersion}
DefaultGroupName=Focus
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
#ifdef VisionPreviewBuild
Compression=none
#else
Compression=lzma2
SolidCompression=yes
#endif
DiskSpanning=no
OutputBaseFilename=Setup
CloseApplications=yes
RestartApplications=no
WizardStyle=modern

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
#ifdef ProbeBuild
Name: "{autoprograms}\Focus API Preview"; Filename: "{app}\Focus.exe"; Parameters: "--mock --backend-only"; WorkingDir: "{app}"; Check: RegisterPreview
#elif defined(VisionPreviewBuild)
Name: "{autoprograms}\Focus Vision Preview"; Filename: "{app}\Focus.exe"; WorkingDir: "{app}"; Check: RegisterPreview
#else
Name: "{autoprograms}\Focus"; Filename: "{app}\Focus.exe"; WorkingDir: "{app}"
#endif

#if defined(ProbeBuild) || defined(VisionPreviewBuild)
[Code]
function RegisterPreview: Boolean;
begin
  Result := ExpandConstant('{param:LOCALTEST|0}') <> '1';
end;
#endif
