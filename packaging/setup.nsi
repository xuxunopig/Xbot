Unicode True
RequestExecutionLevel user
SetCompressor /SOLID zlib
!include MUI2.nsh
!include x64.nsh
!include WinVer.nsh
!include LogicLib.nsh
!include FileFunc.nsh
!include Sections.nsh
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\XbotCommunity"
Var Mode
Name "Xbot"
OutFile "Xbot-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\Xbot"
InstallDirRegKey HKCU "Software\XbotCommunity" "InstallDir"
BrandingText "Xbot 1.0.1"
VIProductVersion "1.0.1.0"
VIAddVersionKey "ProductName" "Xbot"
VIAddVersionKey "ProductVersion" "1.0.1"
VIAddVersionKey "FileVersion" "1.0.1"
VIAddVersionKey "FileDescription" "Xbot 安装程序"
VIAddVersionKey "LegalCopyright" "Xbot contributors"
!define MUI_ICON "payload\web\app.ico"
!define MUI_UNICON "payload\web\app.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "欢迎安装 Xbot"
!define MUI_WELCOMEPAGE_TEXT "本机微信 AI 助手$\r$\n$\r$\n安装包已包含运行环境。首次启动后，请配置模型供应商并用本人微信扫码。升级时将自动停用旧版并保留原有数据，请先完成正在处理的任务。$\r$\n$\r$\n模型服务可能产生费用。微信和模型服务均由各自平台提供。"
!insertmacro MUI_PAGE_WELCOME
!define MUI_LICENSEPAGE_TEXT_TOP "请阅读 Xbot 与随附运行环境的许可。"
!define MUI_LICENSEPAGE_BUTTON "同意并继续"
!insertmacro MUI_PAGE_LICENSE "terms.txt"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "打开 Xbot 管理中心"
!define MUI_FINISHPAGE_RUN_FUNCTION Launch
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function Launch
  Exec '"$INSTDIR\runtime\pythonw.exe" -IB -m xbot'
FunctionEnd

Section "Xbot 主程序和运行环境" core
  SectionIn RO
  SetShellVarContext current
  StrCpy $1 "$INSTDIR" 2
  StrCmp $1 "\\" unsafeFolder
  ReadRegStr $0 HKCU "Software\XbotCommunity" "InstallDir"
  ${If} $0 != ""
  ${AndIf} $0 != "$INSTDIR"
    MessageBox MB_OK "已有 Xbot 安装。更换目录前请先卸载原版本。" /SD IDOK
    Abort
  ${EndIf}
  StrLen $0 "$INSTDIR"
  ${If} $0 > 155
    MessageBox MB_OK|MB_ICONSTOP "安装路径过长，请选择较短的本机目录。" /SD IDOK
    Abort
  ${EndIf}
  StrCpy $Mode "new"
  ReadRegStr $0 HKCU "Software\XbotCommunity" "InstallDir"
  StrCmp $0 "" stage
    ReadRegStr $1 HKCU "${UNKEY}" "UninstallString"
    StrCmp $1 '"$INSTDIR\Uninstall.exe"' 0 unsafeFolder
    ReadRegStr $Mode HKCU "${UNKEY}" "DisplayVersion"
    StrCmp $Mode "1.0.0" stage
    StrCmp $Mode "1.0.1" stage unsafeFolder
  stage:
    InitPluginsDir
    ClearErrors
    SetOutPath "$PLUGINSDIR"
    File "maintenance.py"
    File "manifest.json"
    !include "install.nsh"
    WriteUninstaller "$PLUGINSDIR\payload\Uninstall.exe"
    IfErrors installFailed
    SetOutPath "$PLUGINSDIR"
    DetailPrint "正在验证程序和安装目录…"
    ExecWait '"$PLUGINSDIR\payload\runtime\pythonw.exe" -IB "$PLUGINSDIR\maintenance.py" "$INSTDIR" "$Mode"' $1
    IfErrors installFailed
    StrCmp $1 0 installed
    StrCmp $1 10 unsafeFolder
    StrCmp $1 11 busyFolder installFailed
  unsafeFolder:
    MessageBox MB_OK|MB_ICONSTOP "请使用本机空目录、保留了数据的原目录，或已登记且未被修改的正式版目录。请勿使用链接或网络路径。" /SD IDOK
    Abort
  busyFolder:
    MessageBox MB_OK|MB_ICONSTOP "请先在管理中心退出 Xbot，再重试安装。" /SD IDOK
    Abort
  installFailed:
    MessageBox MB_OK|MB_ICONSTOP "安装未完成，请检查剩余空间、写入权限和文件占用后重试。" /SD IDOK
    Abort
  installed:
  SetOutPath "$INSTDIR"
  WriteRegStr HKCU "Software\XbotCommunity" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "Xbot 开源版"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "1.0.1"
  WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\web\app.ico"
  WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  CreateShortcut "$SMPROGRAMS\Xbot 开源版.lnk" "$INSTDIR\runtime\pythonw.exe" "-IB -m xbot" "$INSTDIR\web\app.ico"
SectionEnd

Section "桌面快捷方式" shortcut
  CreateShortcut "$DESKTOP\Xbot 开源版.lnk" "$INSTDIR\runtime\pythonw.exe" "-IB -m xbot" "$INSTDIR\web\app.ico"
SectionEnd

Section /o "登录 Windows 时在后台启动" autostart
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "XbotCommunity" '"$INSTDIR\runtime\pythonw.exe" -IB -m xbot --quiet'
SectionEnd

Function .onInit
  IfSilent 0 interactive
  ${GetParameters} $0
  ${GetOptions} $0 "/ACCEPTTERMS=" $1
  StrCmp $1 "1" interactive
    SetErrorLevel 3
    Abort
  interactive:
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "请在 64 位 Windows 10 或 11 电脑上安装。" /SD IDOK
    Abort
  ${EndIf}
  SetShellVarContext current
  ReadRegStr $0 HKCU "Software\XbotCommunity" "InstallDir"
  StrCmp $0 "" done
  IfFileExists "$DESKTOP\Xbot 开源版.lnk" checkRun
    !insertmacro UnselectSection ${shortcut}
  checkRun:
  ReadRegStr $1 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "XbotCommunity"
  StrCmp $1 '"$0\runtime\pythonw.exe" -IB -m xbot --quiet' 0 done
    !insertmacro SelectSection ${autostart}
  done:
FunctionEnd

!macro VerifyDirectory PATH
  System::Call 'kernel32::GetFileAttributesW(w "${PATH}") i.r8'
  ${If} $8 != -1
    IntOp $9 $8 & 0x400
    ${If} $9 != 0
      MessageBox MB_OK|MB_ICONSTOP "安装目录中有指向其他位置的链接，已停止卸载。请检查安装目录。" /SD IDOK
      Abort
    ${EndIf}
  ${EndIf}
!macroend

Section "Uninstall"
  SetShellVarContext current
  ReadRegStr $0 HKCU "Software\XbotCommunity" "InstallDir"
  ${If} $0 != "$INSTDIR"
    Abort
  ${EndIf}
  !include "guards.nsh"
  InitPluginsDir
  ClearErrors
  SetOutPath "$PLUGINSDIR"
  File "maintenance.py"
  File "manifest.json"
  !include "stop.nsh"
  SetOutPath "$PLUGINSDIR"
  IfErrors stopFailed
  ExecWait '"$PLUGINSDIR\payload\runtime\pythonw.exe" -IB "$PLUGINSDIR\maintenance.py" "$INSTDIR" uninstall' $1
  IfErrors stopFailed
  StrCmp $1 0 stopped
  stopFailed:
    MessageBox MB_OK "请先退出 Xbot，确认安装目录没有外部链接后再重试卸载。" /SD IDOK
    Abort
  stopped:
  ClearErrors
  !include "uninstall.nsh"
  ${If} ${Errors}
    MessageBox MB_OK "部分文件正在使用，请关闭相关程序后重试卸载。" /SD IDOK
    Abort
  ${EndIf}
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "XbotCommunity"
  DeleteRegKey HKCU "Software\XbotCommunity"
  DeleteRegKey HKCU "${UNKEY}"
  Delete "$SMPROGRAMS\Xbot 开源版.lnk"
  Delete "$DESKTOP\Xbot 开源版.lnk"
  MessageBox MB_YESNO|MB_DEFBUTTON2 "同时删除此电脑上 Xbot 所有账号的聊天记录、附件、角色、提醒、记忆和密钥吗？此操作无法撤销。" /SD IDNO IDNO keep
  Delete "$INSTDIR\Data\xbot.sqlite3"
  Delete "$INSTDIR\Data\xbot.sqlite3-shm"
  Delete "$INSTDIR\Data\xbot.sqlite3-wal"
  Delete "$INSTDIR\Data\account-2.sqlite3"
  Delete "$INSTDIR\Data\account-2.sqlite3-wal"
  Delete "$INSTDIR\Data\account-2.sqlite3-shm"
  Delete "$INSTDIR\Data\account-3.sqlite3"
  Delete "$INSTDIR\Data\account-3.sqlite3-wal"
  Delete "$INSTDIR\Data\account-3.sqlite3-shm"
  Delete "$INSTDIR\Data\account-4.sqlite3"
  Delete "$INSTDIR\Data\account-4.sqlite3-wal"
  Delete "$INSTDIR\Data\account-4.sqlite3-shm"
  Delete "$INSTDIR\Data\.xbot"
  Delete "$INSTDIR\Data\instance.lock"
  Delete "$INSTDIR\Data\session"
  Delete "$INSTDIR\Data\session.new"
  RMDir "$INSTDIR\Data\Temp"
  RMDir "$INSTDIR\Data"
  keep:
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd

