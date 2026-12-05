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
#elif defined(VisionPreviewBuild)
AppId={{04C7548E-17B0-4498-8274-FCCD0996CC5E}
AppName=Focus Vision Preview
DefaultDirName={localappdata}\Programs\Focus Vision Preview
UninstallDisplayName=Focus Vision Preview
#elif defined(WorkstationPreviewBuild)
AppId={{629802A7-A546-4E97-A257-8FF75665C481}
AppName=Focus Workstation Preview
DefaultDirName={localappdata}\Programs\Focus Workstation Preview
UninstallDisplayName=Focus Workstation Preview
#elif defined(MentorDemoBuild)
AppId={{BA944CD7-C601-49C7-BC17-D06FCA6E85EC}
AppName=Focus 6.0.2 Local Demo
DefaultDirName={localappdata}\Programs\Focus 6.0.2 Local Demo
UninstallDisplayName=Focus 6.0.2 Local Demo
#elif defined(FocusRelease)
AppId={{FC0FD100-715B-4A16-A60C-11BB1A1DFDA0}
AppName=Фокус
DefaultDirName={localappdata}\Programs\Focus 1.0
UninstallDisplayName=Фокус 1.0
#else
AppId={{5914A91A-CCB6-430C-8C3B-EE18C7B26AAE}
AppName=Focus
DefaultDirName={localappdata}\Programs\Focus
#endif

AppVersion={#AppVersion}
#ifdef BrandIcon
SetupIconFile={#BrandIcon}
#endif
CreateUninstallRegKey=RegisterInstall
DefaultGroupName=Focus
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
DisableProgramGroupPage=yes
#ifdef VisionPreviewBuild
Compression=none
#elif defined(WorkstationPreviewBuild)
Compression=lzma2/fast
SolidCompression=yes
#else
Compression=lzma2/fast
SolidCompression=no
#endif
DiskSpanning=no
OutputBaseFilename=Setup
CloseApplications=yes
RestartApplications=no
WizardStyle=modern

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "\payload\weights\*.gguf"

Source: "{#BuildDir}\payload\weights\*.gguf"; DestDir: "{app}\payload\weights"; Flags: ignoreversion nocompression skipifsourcedoesntexist

[Icons]
#ifdef ProbeBuild
Name: "{autoprograms}\Focus API Preview"; Filename: "{app}\Focus.exe"; Parameters: "--mock --backend-only"; WorkingDir: "{app}"; Check: RegisterInstall
#elif defined(VisionPreviewBuild)
Name: "{autoprograms}\Focus Vision Preview"; Filename: "{app}\Focus.exe"; WorkingDir: "{app}"; Check: RegisterInstall
#elif defined(WorkstationPreviewBuild)
Name: "{autoprograms}\Focus Workstation Preview"; Filename: "{app}\Focus.exe"; Parameters: "--mock"; WorkingDir: "{app}"; Check: RegisterInstall
#elif defined(MentorDemoBuild)
Name: "{autoprograms}\Focus 6.0.2 · Qwen"; Filename: "{app}\Focus.exe"; Parameters: "--real --data-dir ""{localappdata}\Focus\Mentors602\Qwen"""; WorkingDir: "{app}"; Check: RegisterInstall
#ifdef BundledLora
Name: "{autoprograms}\Focus 6.0.2 · LoRA"; Filename: "{app}\Focus.exe"; Parameters: "--lora --data-dir ""{localappdata}\Focus\Mentors602\LoRA"""; WorkingDir: "{app}"; Check: RegisterInstall
#endif
#elif defined(FocusRelease)
Name: "{autoprograms}\Фокус 1.0"; Filename: "{app}\Focus.exe"; WorkingDir: "{app}"; Check: RegisterInstall
#ifdef BundledLora
Name: "{autoprograms}\Фокус 1.0 · Qwen"; Filename: "{app}\Focus.exe"; Parameters: "--real"; WorkingDir: "{app}"; Check: RegisterInstall
#endif
#else
Name: "{autoprograms}\Focus"; Filename: "{app}\Focus.exe"; WorkingDir: "{app}"; Check: RegisterInstall
Name: "{autoprograms}\Focus Демо"; Filename: "{app}\Focus.exe"; Parameters: "--real --data-dir ""{localappdata}\Focus\QwenDemo"""; WorkingDir: "{app}"; Check: RegisterInstall
#ifdef BundledLora
Name: "{autoprograms}\Focus Демо LoRA"; Filename: "{app}\Focus.exe"; Parameters: "--lora --data-dir ""{localappdata}\Focus\LoRADemo"""; WorkingDir: "{app}"; Check: RegisterInstall
#endif
Name: "{autoprograms}\Focus Контрольные кадры"; Filename: "{app}\Focus.exe"; Parameters: "--mock"; WorkingDir: "{app}"; Check: RegisterInstall
#endif

[Code]
function RegisterInstall: Boolean;
begin
  Result := ExpandConstant('{param:LOCALTEST|0}') <> '1';
end;
