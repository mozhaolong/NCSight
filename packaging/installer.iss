; NCSight 海视 — Inno Setup 6 一键安装向导
; 由 scripts/build_exe.py --installer 调用，可传入：
;   /DAppVersion=<版本号> /DSourceDir=<PyInstaller 产物目录> /DOutputDir=<输出目录>
; 未传入时使用下方默认值，便于手动编译测试。

#ifndef AppVersion
  #define AppVersion "0.7.5"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\NCSight"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{B8A7C1E2-4D3F-4E6A-9C1B-7D2E5F8A9B0C}
AppName=NCSight 海视
AppVersion={#AppVersion}
AppVerName=NCSight 海视 {#AppVersion}
AppPublisher=NCSight
AppPublisherURL=https://github.com/mozhaolong/NCSight
AppSupportURL=https://github.com/mozhaolong/NCSight
AppUpdatesURL=https://github.com/mozhaolong/NCSight/releases
DefaultDirName={autopf}\NCSight
DefaultGroupName=NCSight 海视
DisableProgramGroupPage=yes
; 普通用户无需管理员权限即可安装到当前用户目录，也允许按需为所有用户安装
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
LicenseFile=..\LICENSE
SetupIconFile=..\NCSight.ico
UninstallDisplayIcon={app}\NCSight.exe
UninstallDisplayName=NCSight 海视
OutputDir={#OutputDir}
OutputBaseFilename=NCSight-{#AppVersion}-Setup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
; 优先使用标准中文语言包；若当前 Inno Setup 安装目录缺少该文件，
; 则回退到 Default.isl 并用下方 [Messages] 的中文覆盖文案，保证零缺文件可编译。
#if FileExists(AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl")
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#else
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"
#endif

[Messages]
chinesesimplified.SetupAppTitle=安装 NCSight 海视
chinesesimplified.SetupWindowTitle=%1 安装程序
chinesesimplified.UninstallAppTitle=卸载
chinesesimplified.UninstallAppFullTitle=%1 卸载
chinesesimplified.WelcomeLabel1=欢迎安装 [name] [ver]
chinesesimplified.WelcomeLabel2=本向导将引导您在计算机上安装 [name/ver]。%n%n建议在继续前关闭其他所有应用程序。
chinesesimplified.SelectDirDesc=选择 [name] 的安装位置。
chinesesimplified.SelectDirLabel3=[name] 将安装到以下文件夹。
chinesesimplified.SelectDirBrowseLabel=点击「下一步」继续；如需更换文件夹，请点击「浏览」。
chinesesimplified.SelectTasksDesc=选择安装程序要执行的附加任务。
chinesesimplified.SelectTasksLabel2=选择要在安装 [name] 时执行的附加任务，然后点击「下一步」。
chinesesimplified.ReadyLabel1=安装程序已准备好在计算机上安装 [name]。
chinesesimplified.ReadyLabel2a=点击「安装」开始；如需检查或修改设置，请点击「上一步」。
chinesesimplified.ReadyLabel2b=点击「安装」开始安装。
chinesesimplified.ExtractingLabel=正在解压文件...
chinesesimplified.InstallingLabel=正在安装 [name]，请稍候...
chinesesimplified.FinishedHeadingLabel=[name] 安装向导完成
chinesesimplified.FinishedLabel=[name] 已成功安装到计算机上。可通过已创建的快捷方式启动程序。
chinesesimplified.FinishedLabelNoIcons=[name] 已成功安装到计算机上。
chinesesimplified.ClickFinish=点击「完成」退出安装向导。
chinesesimplified.ButtonBack=< 上一步(&B)
chinesesimplified.ButtonNext=下一步(&N) >
chinesesimplified.ButtonInstall=安装(&I)
chinesesimplified.ButtonCancel=取消
chinesesimplified.ButtonFinish=完成(&F)
chinesesimplified.ExitSetupTitle=退出安装
chinesesimplified.ExitSetupMessage=安装尚未完成。如果现在退出，程序将不会被安装。%n%n确定要退出安装吗？
chinesesimplified.ConfirmUninstall=确定要彻底卸载 %1 及其所有组件吗？
chinesesimplified.UninstalledAll=%1 已成功从计算机中删除。

[CustomMessages]
english.RunApp=Launch NCSight 海视 now
chinesesimplified.RunApp=立即运行 NCSight 海视
english.DesktopIcon=Create a &desktop shortcut
chinesesimplified.DesktopIcon=创建桌面快捷方式(&D)
english.AddCliToPath=Add the ncsight-cli command-line tool to the current user PATH
chinesesimplified.AddCliToPath=将命令行工具 ncsight-cli 添加到当前用户 PATH(&P)
english.AdditionalIcons=Additional shortcuts:
chinesesimplified.AdditionalIcons=附加快捷方式：

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce
Name: "addtopath"; Description: "{cm:AddCliToPath}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; 递归打包 onedir 产物（保留独立 DLL / PYD 目录结构，满足 LGPL-3.0 合规要求）
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\NCSight 海视"; Filename: "{app}\NCSight.exe"; IconFilename: "{app}\NCSight.exe"
Name: "{group}\卸载 NCSight 海视"; Filename: "{uninstallexe}"; IconFilename: "{app}\NCSight.exe"
Name: "{autodesktop}\NCSight 海视"; Filename: "{app}\NCSight.exe"; IconFilename: "{app}\NCSight.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\NCSight.exe"; Description: "{cm:RunApp}"; Flags: nowait postinstall skipifsilent

[Registry]
; 可选任务：把 ncsight-cli 所在目录安全追加到当前用户 PATH（不写系统级 PATH，且避免重复追加）
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Check: NeedsAddPath(ExpandConstant('{app}')); Tasks: addtopath

[Code]
function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Param + ';', ';' + OrigPath + ';') = 0;
end;

procedure RemoveFromUserPath(const Dir: string);
var
  OrigPath, NewPath, Token: string;
  P: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
    exit;
  NewPath := '';
  while OrigPath <> '' do
  begin
    P := Pos(';', OrigPath);
    if P = 0 then
    begin
      Token := OrigPath;
      OrigPath := '';
    end
    else
    begin
      Token := Copy(OrigPath, 1, P - 1);
      OrigPath := Copy(OrigPath, P + 1, Length(OrigPath));
    end;
    if (Token <> '') and (CompareText(Token, Dir) <> 0) then
    begin
      if NewPath <> '' then
        NewPath := NewPath + ';';
      NewPath := NewPath + Token;
    end;
  end;
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    RemoveFromUserPath(ExpandConstant('{app}'));
end;
