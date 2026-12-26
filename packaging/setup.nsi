Unicode True
RequestExecutionLevel user
SetCompressor /SOLID zlib
!include MUI2.nsh
!include x64.nsh
!include WinVer.nsh
!include LogicLib.nsh
!include FileFunc.nsh
Name "Xbot"
OutFile "Xbot-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\Xbot"
InstallDirRegKey HKCU "Software\XbotCommunity" "InstallDir"
BrandingText "Xbot 1.0.0"
VIProductVersion "1.0.0.0"
VIAddVersionKey "ProductName" "Xbot"
VIAddVersionKey "ProductVersion" "1.0.0"
VIAddVersionKey "FileVersion" "1.0.0"
VIAddVersionKey "FileDescription" "Xbot 安装程序"
VIAddVersionKey "LegalCopyright" "Xbot contributors"
!define MUI_ICON "payload\web\app.ico"
!define MUI_UNICON "payload\web\app.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "欢迎安装 Xbot"
!define MUI_WELCOMEPAGE_TEXT "本机微信 AI 助手$\r$\n$\r$\n安装包已包含运行环境。首次启动后，请配置你自己的 OpenAI API 密钥并用本人微信扫码。$\r$\n$\r$\n模型服务可能产生费用。微信和模型服务均由各自平台提供。"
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
FunctionEnd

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
  ; Only an empty folder or data kept by this installer can be reused.
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR") i.r2'
  IntOp $3 $2 & 0x400
  ${If} $2 != -1
  ${AndIf} $3 != 0
    Goto unsafeFolder
  ${EndIf}
  FindFirst $0 $1 "$INSTDIR\*"
  nextEntry:
    StrCmp $1 "" checkedFolder
    StrCmp $1 "." advanceEntry
    StrCmp $1 ".." advanceEntry
    StrCmp $1 "Data" 0 rejectFolder
    System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\Data") i.r2'
    IntOp $3 $2 & 0x400
    IntCmp $3 0 +2
    Goto rejectFolder
    ClearErrors
    FileOpen $3 "$INSTDIR\Data\.xbot" r
    IfErrors rejectFolder
    FileRead $3 $2
    FileClose $3
    StrCmp $2 "XbotCommunity-1" advanceEntry rejectFolder
  advanceEntry:
    FindNext $0 $1
    Goto nextEntry
  rejectFolder:
    FindClose $0
  unsafeFolder:
    MessageBox MB_OK|MB_ICONSTOP "请选择仅本人使用的本机空文件夹，或卸载时只保留了 Xbot 数据的原目录。" /SD IDOK
    Abort
  checkedFolder:
    FindClose $0
  ClearErrors
  CreateDirectory "$INSTDIR\Data"
  IfErrors unsafeFolder
  IfFileExists "$INSTDIR\Data\.xbot" marked
    FileOpen $0 "$INSTDIR\Data\.xbot" w
    IfErrors unsafeFolder
    FileWrite $0 "XbotCommunity-1"
    FileClose $0
    IfErrors unsafeFolder
  marked:
  SetOutPath "$INSTDIR"
  ClearErrors
  !include "install.nsh"
  IfErrors 0 +3
    MessageBox MB_OK "安装失败，请检查空间和目录写入权限。" /SD IDOK
    Abort
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\XbotCommunity" "InstallDir" "$INSTDIR"
  !define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\XbotCommunity"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "Xbot 开源版"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "1.0.0"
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
  IfFileExists "$INSTDIR\runtime\pythonw.exe" stopApp
  IfFileExists "$INSTDIR\Data\session" 0 stopped
  stopApp:
  ClearErrors
  ExecWait '"$INSTDIR\runtime\pythonw.exe" -IB -m xbot --stop' $1
  ${If} ${Errors}
  ${OrIf} $1 != 0
    MessageBox MB_OK "请先在管理中心退出 Xbot，再重新卸载。" /SD IDOK
    Abort
  ${EndIf}
  Sleep 750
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
  MessageBox MB_YESNO|MB_DEFBUTTON2 "同时删除此电脑上的 Xbot 聊天记录、附件、角色、提醒、记忆和密钥吗？此操作无法撤销。" /SD IDNO IDNO keep
  Delete "$INSTDIR\Data\xbot.sqlite3"
  Delete "$INSTDIR\Data\xbot.sqlite3-shm"
  Delete "$INSTDIR\Data\xbot.sqlite3-wal"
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

