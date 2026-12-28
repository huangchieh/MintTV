Unicode True
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "WinVer.nsh"

!define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\MintTV"
!define EDGE "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
!define RUNKEY "Software\Microsoft\Windows\CurrentVersion\Run"
Name "MintTV ${VERSION}"
OutFile "MintTV-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\MintTV"
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetCompressorDictSize 32
ManifestDPIAware true
ShowInstDetails nevershow
ShowUninstDetails nevershow
BrandingText "MintTV  ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "MintTV"
VIAddVersionKey /LANG=2052 "FileDescription" "MintTV 安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "MintTV"

!define MUI_ICON "MintTV.ico"
!define MUI_UNICON "MintTV.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "安装 MintTV 网络电视"
!define MUI_WELCOMEPAGE_TEXT "适用于 Windows 10 / 11 64 位。$\r$\n$\r$\n只为当前用户安装。更新前请先按 Ctrl+Q 退出 MintTV，现有频道和音量设置会保留。$\r$\n$\r$\n央视、四川卫视等官网频道需要 Microsoft Edge WebView2。若电脑缺少此组件，安装时会询问是否联网补装。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\app\MintTV.exe"
!define MUI_FINISHPAGE_RUN_TEXT "打开 MintTV"
!define MUI_FINISHPAGE_TEXT "用数字键和回车选台。按 ↓ 增大台号，按 ↑ 减小台号。$\r$\n$\r$\n1 央视综合    13 央视新闻$\r$\n20 四川卫视    33 成都新闻综合$\r$\n$\r$\n按 Esc 返回窗口，再按一次保存并退出。$\r$\n点最大化可全屏。也可按 Ctrl+Q 退出。"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

!macro ExitIfPlaying
    System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "Local\MintTV-Player") p.r0'
    ${If} $0 != 0
        System::Call 'kernel32::CloseHandle(p r0)'
        MessageBox MB_OK|MB_ICONEXCLAMATION "请先在 MintTV 中按 Ctrl+Q 退出，再重新运行安装或卸载程序。" /SD IDOK
        SetErrorLevel 32
        Abort
    ${EndIf}
!macroend

Function .onInit
    ${IfNot} ${RunningX64}
    ${OrIfNot} ${AtLeastBuild} 17763
        MessageBox MB_OK|MB_ICONSTOP "需要 64 位 Windows 10 1809 及以上版本或 Windows 11。" /SD IDOK
        SetErrorLevel 2
        Abort
    ${EndIf}
    SetShellVarContext current
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\MintTV"
    !insertmacro ExitIfPlaying
FunctionEnd

Function un.onInit
    SetShellVarContext current
    !insertmacro ExitIfPlaying
FunctionEnd

Function CheckWebView
    SetRegView 32
    ReadRegStr $0 HKLM "${EDGE}" "pv"
    ${If} $0 == ""
    ${OrIf} $0 == "0.0.0.0"
        ReadRegStr $0 HKCU "${EDGE}" "pv"
    ${EndIf}
    ${If} $0 == ""
    ${OrIf} $0 == "0.0.0.0"
        MessageBox MB_YESNO|MB_ICONQUESTION "没有检测到 Microsoft Edge WebView2。是否现在从微软下载并安装运行时？$\r$\n$\r$\n选择“否”仍可安装 MintTV，官网频道须补装此组件后才能观看。" /SD IDNO IDNO done
        InitPluginsDir
        SetOutPath "$PLUGINSDIR"
        File "MicrosoftEdgeWebview2Setup.exe"
        ClearErrors
        ExecWait '"$PLUGINSDIR\MicrosoftEdgeWebview2Setup.exe" /silent /install' $1
        ${If} ${Errors}
        ${OrIf} $1 != 0
            MessageBox MB_OK|MB_ICONEXCLAMATION "微软运行时未能自动安装。请稍后重新运行安装包，或从微软官网下载 WebView2 Evergreen 运行时。" /SD IDOK
        ${EndIf}
    ${EndIf}
    done:
    SetRegView 64
FunctionEnd

Section "MintTV 播放器和内置频道" Main
    SectionIn RO
    Call CheckWebView
    SetOutPath "$INSTDIR\app"
    SetOverwrite on
    File /r "app\*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\MintTV"
    CreateShortcut "$SMPROGRAMS\MintTV\MintTV.lnk" "$INSTDIR\app\MintTV.exe"
    CreateShortcut "$SMPROGRAMS\MintTV\使用说明.lnk" "$INSTDIR\app\README.txt"
    WriteRegStr HKCU "${UNINST}" "DisplayName" "MintTV"
    WriteRegStr HKCU "${UNINST}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${UNINST}" "DisplayIcon" "$INSTDIR\app\MintTV.exe,0"
    WriteRegStr HKCU "${UNINST}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINST}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${UNINST}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${UNINST}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINST}" "NoRepair" 1
    SectionGetSize ${Main} $2
    WriteRegDWORD HKCU "${UNINST}" "EstimatedSize" $2
SectionEnd

Section "创建桌面快捷方式" Desktop
    CreateShortcut "$DESKTOP\MintTV.lnk" "$INSTDIR\app\MintTV.exe"
SectionEnd

Section /o "登录 Windows 后自动打开 MintTV" Startup
    WriteRegStr HKCU "${RUNKEY}" "MintTV" '"$INSTDIR\app\MintTV.exe"'
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
    !insertmacro MUI_DESCRIPTION_TEXT ${Main} "包含播放器、默认台表、字体布局和运行库。无需另装 Python、Qt 或 mpv。"
    !insertmacro MUI_DESCRIPTION_TEXT ${Desktop} "从桌面的橙色电视图标打开 MintTV。"
    !insertmacro MUI_DESCRIPTION_TEXT ${Startup} "仅在当前用户登录 Windows 后自动全屏播放。默认关闭。"
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
    SetRegView 64
    Delete "$DESKTOP\MintTV.lnk"
    Delete "$SMPROGRAMS\MintTV\MintTV.lnk"
    Delete "$SMPROGRAMS\MintTV\使用说明.lnk"
    RMDir "$SMPROGRAMS\MintTV"
    DeleteRegValue HKCU "${RUNKEY}" "MintTV"
    DeleteRegKey HKCU "${UNINST}"
    !include "uninstall-files.nsh"
    RMDir "$INSTDIR\app"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
SectionEnd
