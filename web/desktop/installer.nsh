; 目录页校验时机：MUI2 的 Directory.nsh 见此 define 即对 PageEx directory 输出 "DirVerify leave"
; （见 NSIS Contrib/Modern UI 2/Pages/Directory.nsh:53-55），使 .onVerifyInstDir 只在点击“下一步”
; 离开目录页时执行一次；否则默认 DirVerify auto 会在目录编辑框每次变化时调用，手动输入路径会连弹提示。
; 必须定义在 MUI_PAGE_DIRECTORY 插入之前：本文件由 electron-builder 注入到生成脚本前缀，
; 早于 installer.nsi 的 !include "MUI2.nsh" 与 assistedInstaller.nsh 的 !insertmacro MUI_PAGE_DIRECTORY。
!define MUI_DIRECTORYPAGE_VERIFYONLEAVE

!macro customInstall
  ; T-039：安装态 runtime\ 与 models\ 与 resources\ 并列，均落在安装目录下；
  ; 二者由引导器（T-040）通过 --runtime-root/--models-dir 显式指向，不再放 %APPDATA%。
  ; 必须在下面的 icacls 收紧之前创建，否则创建动作要等 ACL 放宽才可能成功。
  ; 升级安装时目录已存在，CreateDirectory 视为成功，不会误报。
  ; T-042 冻结契约 2：升级/覆盖安装只替换代码载荷（resources\ 及根级文件由安装器覆盖），
  ; 本宏与整个安装流程都不包含任何删除/重置 runtime\、models\ 的动作——两棵子树内的
  ; venv、manifest、模型文件与哨兵文件在升级过程中字节不变，这里只做幂等的 CreateDirectory。
  DetailPrint "Creating the DubStudio runtime and model directories..."
  ClearErrors
  CreateDirectory "$INSTDIR\runtime"
  ${If} ${Errors}
    Abort "Could not create the DubStudio runtime directory. Installation cancelled."
  ${EndIf}
  ClearErrors
  CreateDirectory "$INSTDIR\models"
  ${If} ${Errors}
    Abort "Could not create the DubStudio models directory. Installation cancelled."
  ${EndIf}
  ; T-058：术语表面向用户可写（导入/删除、导入时写回课程映射），目录由载荷落地后仍幂等创建，
  ; 确保下面的 icacls 作用对象一定存在。
  ClearErrors
  CreateDirectory "$INSTDIR\resources\glossary"
  ${If} ${Errors}
    Abort "Could not create the DubStudio glossary directory. Installation cancelled."
  ${EndIf}

  ; T-038 ACL 矩阵（docs/tasks/T-038-install-dir-acl.md 冻结契约 1）：
  ;   根 = Users (OI)(CI)(RX)、Administrators/SYSTEM (OI)(CI)(F)，关闭继承；
  ;   仅 runtime\、models\ 对 Users 追加 (OI)(CI)(M)（保留自根的继承 RX，有效权限为 Modify）。
  ;   代码与载荷（resources\、locales\、*.exe/*.dll/*.pak）保持只读，不给 Users (F)。
  ; 三次 icacls 分开调用（根、runtime、models），失败项可直接定位；
  ; 任一步返回非 0 立即 Abort，不允许装完才发现权限没设上。
  DetailPrint "Securing the installation directory: read-only code, writable runtime and models..."
  nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR" /inheritance:r /grant:r "*S-1-5-32-545:(OI)(CI)(RX)" "*S-1-5-32-544:(OI)(CI)(F)" "*S-1-5-18:(OI)(CI)(F)"'
  Pop $0
  ${If} $0 != 0
    Abort "Could not secure the DubStudio installation directory."
  ${EndIf}

  ; 两棵子树：/grant:r 覆盖同 SID 的显式项，重复执行/升级不叠加重复 ACE（幂等）；
  ; /T 只对已存在对象重写 ACL（含升级前遗留的旧文件），不删除、不重置任何内容。
  ; 不做 /inheritance:r —— 自根的 (RX) 继承必须保留，最终有效权限是继承 RX ∪ 显式 M。
  nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\runtime" /grant:r "*S-1-5-32-545:(OI)(CI)(M)" /T'
  Pop $0
  ${If} $0 != 0
    Abort "Could not secure the DubStudio installation directory."
  ${EndIf}

  nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\models" /grant:r "*S-1-5-32-545:(OI)(CI)(M)" /T'
  Pop $0
  ${If} $0 != 0
    Abort "Could not secure the DubStudio installation directory."
  ${EndIf}

  ; T-058 术语表与课程映射（docs/DESIGN.md §11.4）：二者是可选可写资源——用户可导入/删除术语表，
  ; 导入时可写回 courses.yaml 的 videos，因此与 runtime\、models\ 同等给 Users 写权限。
  ; 用 /grant（追加）而非 /grant:r：保留自 resources\ 根继承的 (RX)，有效权限为 RX ∪ M；
  ; 只对这两个对象授权，resources\ 其余子树保持只读。失败语义与上面两条一致（立即 Abort）。
  nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\resources\glossary" /grant "*S-1-5-32-545:(OI)(CI)(M)"'
  Pop $0
  ${If} $0 != 0
    Abort "Could not secure the DubStudio installation directory."
  ${EndIf}

  nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\resources\pipeline\asr\courses.yaml" /grant "*S-1-5-32-545:(M)"'
  Pop $0
  ${If} $0 != 0
    Abort "Could not secure the DubStudio installation directory."
  ${EndIf}
!macroend

!macro customUnInstall
  ; T-042（docs/tasks/T-042-upgrade-uninstall-retention.md 冻结契约 1/3）：卸载只删代码载荷，
  ; $INSTDIR\runtime 与 $INSTDIR\models 原样保留——不迁移、不复制、不压缩、不清空，
  ; 也不再有整树删除（默认删除块已被下方 customRemoveFiles 整体替换）。
  ; 因此卸载后 $INSTDIR 可能非空，属预期，不报错、不回滚。
  ;
  ; 先在删除发生前给一次可见说明，让用户知道环境会留下；只说明，不提供“同时删除”按钮。
  ; 无人值守不能弹窗：自动更新时 electron-builder 用 /S 调旧卸载器
  ; （app-builder-lib/templates/nsis/include/installUtil.nsh:224、:230 的 ExecWait '... /S ...'），
  ; 手动静默卸载同理；故静默时用 IfSilent 跳过 MessageBox，只留 DetailPrint 痕迹。
  DetailPrint "Removing DubStudio program files. runtime and models are kept in $INSTDIR (about 26 GB); glossary and the course mapping file are kept as well; delete them manually if not needed."
  IfSilent +2 0
    MessageBox MB_OK|MB_ICONINFORMATION "卸载会删除程序本体，但 runtime 与 models 会保留在安装目录，约占 26G；术语表（glossary）与课程映射文件会保留；如不需要请手动删除。"

  ; T-038：卸载只需要“删得掉代码载荷”，因此只给代码区临时补删除所需权限；
  ; runtime\、models\ 不加授权、不删文件（保留策略见 T-042）。
  ; 本宏在 electron-builder 的删除块之前执行（uninstaller.nsh:156 先 customUnInstall，
  ; :161 才 customRemoveFiles），权限必须先补上才有效。
  ; 失败只记日志不 Abort：卸载流程不能因为权限补不上而卡死，残留由删除步骤自然暴露。
  DetailPrint "Preparing installation files for removal..."
  ; 1) 根对象：非继承的 (M,DC)。(M) 本身不含 FILE_DELETE_CHILD，只给 M 时根级散落文件
  ;    （*.exe/*.dll/*.pak）与 resources\、locales\ 这两棵子树本身仍会 Access denied，必须显式带 DC。
  ;    T-042 之后卸载/升级都不再整树重命名 $INSTDIR，这里的 DC 只服务于删根级文件与两棵子树。
  ;    用 /grant（追加）而非 /grant:r：保留根上原有的 (OI)(CI)(RX)，卸载中断也不会让矩阵退化；
  ;    不带 (OI)/(CI) 即不向下传播，runtime\、models\ 的现有 ACL 不受影响。
  nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR" /grant "*S-1-5-32-545:(M,DC)"'
  Pop $0
  ${If} $0 != 0
    DetailPrint "Warning: could not grant removal permissions on $INSTDIR (icacls exit $0)."
  ${EndIf}

  ; 2) 代码载荷树：递归补 (OI)(CI)(M)，覆盖 resources\、locales\ 下已有的继承 RX 对象。
  ;    仅这两棵子树，不触碰 runtime\、models\。
  ${If} ${FileExists} "$INSTDIR\resources\*.*"
    nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\resources" /grant:r "*S-1-5-32-545:(OI)(CI)(M)" /T'
    Pop $0
    ${If} $0 != 0
      DetailPrint "Warning: could not grant removal permissions on $INSTDIR\resources (icacls exit $0)."
    ${EndIf}
  ${EndIf}

  ${If} ${FileExists} "$INSTDIR\locales\*.*"
    nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\locales" /grant:r "*S-1-5-32-545:(OI)(CI)(M)" /T'
    Pop $0
    ${If} $0 != 0
      DetailPrint "Warning: could not grant removal permissions on $INSTDIR\locales (icacls exit $0)."
    ${EndIf}
  ${EndIf}

  ; 3) T-058 保留白名单：卸载后会留下的 resources\glossary 与 resources\pipeline\asr\courses.yaml
  ;    照既有模式在删除前补一次 Users 写权限，保证卸载后标准用户仍可导入/删除术语表、
  ;    导入时写回课程映射（同 runtime\、models\ 的可写语义）。失败只记日志不 Abort。
  ${If} ${FileExists} "$INSTDIR\resources\glossary\*.*"
    nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\resources\glossary" /grant "*S-1-5-32-545:(OI)(CI)(M)"'
    Pop $0
    ${If} $0 != 0
      DetailPrint "Warning: could not grant write permissions on $INSTDIR\resources\glossary (icacls exit $0)."
    ${EndIf}
  ${EndIf}

  ${If} ${FileExists} "$INSTDIR\resources\pipeline\asr\courses.yaml"
    nsExec::ExecToLog '"$SYSDIR\icacls.exe" "$INSTDIR\resources\pipeline\asr\courses.yaml" /grant "*S-1-5-32-545:(M)"'
    Pop $0
    ${If} $0 != 0
      DetailPrint "Warning: could not grant write permissions on $INSTDIR\resources\pipeline\asr\courses.yaml (icacls exit $0)."
    ${EndIf}
  ${EndIf}
!macroend

; T-042 冻结契约 1：electron-builder 在 uninstaller.nsh:161-188 用本宏**整体替换**默认删除块
; （默认块 = :164-182 的 un.atomicRMDir 重命名 + :187 的整树递归删除），
; 只要定义了 customRemoveFiles，那两段都不会生成。
; 这里按显式白名单删除代码载荷：$INSTDIR\runtime 与 $INSTDIR\models 永不出现在删除清单里；
; 二者是用户环境（venv + 模型，约 26G，T-039 落在安装目录），卸载后交给用户手动删除。
; T-058 起 resources\glossary 与 resources\pipeline\asr\courses.yaml 也进同一保留白名单
; （术语表是可选资源，课程映射在导入 videos 时会写回），resources\ 因此改为子项级删除。
; 顺序：先删文件（根级载荷 + 载荷子树内的文件），再删目录；$INSTDIR 本身始终不删，
; 目录因此可能非空，属预期，不报错、不回滚、不迁移。
!macro customRemoveFiles
  DetailPrint "Removing DubStudio program files (runtime and models are kept)..."
  ; 释放对 $INSTDIR 的当前目录句柄，避免删除其内容时被自身 cwd 占位（同 uninstaller.nsh:185 的做法）。
  SetOutPath $TEMP
  ClearErrors

  ; 1) 根级代码载荷文件：逐个列名，只覆盖 Electron 运行时实际落地的名字与扩展名，
  ;    不用“删目录下一切”的写法。${APP_EXECUTABLE_FILENAME} 见 common.nsh:16（= DubStudio.exe）。
  ;    卸载器自身（${UNINSTALL_FILENAME}）也落在根级且以 .exe 结尾，由下面的 *.exe 覆盖；
  ;    正在运行的副本删不掉时 Delete 静默失败，NSIS 退出时自行清理，不影响流程与退出码。
  Delete "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
  Delete "$INSTDIR\uninstallerIcon.ico"
  Delete "$INSTDIR\LICENSE.electron.txt"
  Delete "$INSTDIR\LICENSES.chromium.html"
  Delete "$INSTDIR\icudtl.dat"
  Delete "$INSTDIR\snapshot_blob.bin"
  Delete "$INSTDIR\v8_context_snapshot.bin"
  Delete "$INSTDIR\vk_swiftshader_icd.json"
  Delete "$INSTDIR\*.dll"
  Delete "$INSTDIR\*.pak"
  Delete "$INSTDIR\*.exe"

  ; 2) 代码载荷子树：resources 与 locales 两棵树里，除下面两个白名单目标外逐项删除
  ;    （app.asar / app.asar.unpacked / server / pipeline / web / python / ffmpeg / elevate.exe
  ;    都在这两棵树下）。删除清单只到 resources、locales 这一层为止，
  ;    不向上、不向下延伸到其它兄弟目录。
  ;
  ;    T-058（docs/DESIGN.md §11.4）：resources\ 不再整树删除，改为**子项级删除**并保留
  ;      · resources\glossary\**（用户术语表，可选资源）
  ;      · resources\pipeline\asr\courses.yaml（课程映射，导入 videos 时会写回）
  ;    两个白名单目标分别是「glossary 整棵子树」与「pipeline\asr 下的单个文件」，
  ;    因此 resources 直接子项跳过 glossary 与 pipeline，pipeline 直接子项只跳过 asr，
  ;    asr 内只跳过 courses.yaml，其余照旧递归删除。
  ;    两遍法：FindFirst/FindNext 枚举时 RMDir /r 删除当前项可能让目录句柄
  ;    跳过兄弟条目，因此先完整枚举一遍把非白名单项名压栈，FindClose 之后
  ;    再逐个出栈删除。白名单保留语义不变：glossary 整棵子树、pipeline\asr
  ;    下的 courses.yaml 一律跳过。
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5

  ${If} ${FileExists} "$INSTDIR\resources\*.*"
    FindFirst $R0 $R1 "$INSTDIR\resources\*.*"
    resourcesLoop:
      StrCmp $R1 "" resourcesCollectDone
      StrCmp $R1 "." resourcesNext
      StrCmp $R1 ".." resourcesNext
      StrCmp $R1 "glossary" resourcesNext
      StrCmp $R1 "pipeline" resourcesNext
      Push $R1
    resourcesNext:
      FindNext $R0 $R1
      Goto resourcesLoop
    resourcesCollectDone:
      FindClose $R0
      Push ""
    resourcesDeleteLoop:
      Pop $R1
      StrCmp $R1 "" resourcesDeleteDone
      RMDir /r "$INSTDIR\resources\$R1"
      Delete "$INSTDIR\resources\$R1"
      Goto resourcesDeleteLoop
    resourcesDeleteDone:
  ${EndIf}

  ${If} ${FileExists} "$INSTDIR\resources\pipeline\*.*"
    FindFirst $R2 $R3 "$INSTDIR\resources\pipeline\*.*"
    pipelineLoop:
      StrCmp $R3 "" pipelineCollectDone
      StrCmp $R3 "." pipelineNext
      StrCmp $R3 ".." pipelineNext
      StrCmp $R3 "asr" pipelineNext
      Push $R3
    pipelineNext:
      FindNext $R2 $R3
      Goto pipelineLoop
    pipelineCollectDone:
      FindClose $R2
      Push ""
    pipelineDeleteLoop:
      Pop $R3
      StrCmp $R3 "" pipelineDeleteDone
      RMDir /r "$INSTDIR\resources\pipeline\$R3"
      Delete "$INSTDIR\resources\pipeline\$R3"
      Goto pipelineDeleteLoop
    pipelineDeleteDone:
  ${EndIf}

  ${If} ${FileExists} "$INSTDIR\resources\pipeline\asr\*.*"
    FindFirst $R4 $R5 "$INSTDIR\resources\pipeline\asr\*.*"
    asrLoop:
      StrCmp $R5 "" asrCollectDone
      StrCmp $R5 "." asrNext
      StrCmp $R5 ".." asrNext
      StrCmp $R5 "courses.yaml" asrNext
      Push $R5
    asrNext:
      FindNext $R4 $R5
      Goto asrLoop
    asrCollectDone:
      FindClose $R4
      Push ""
    asrDeleteLoop:
      Pop $R5
      StrCmp $R5 "" asrDeleteDone
      RMDir /r "$INSTDIR\resources\pipeline\asr\$R5"
      Delete "$INSTDIR\resources\pipeline\asr\$R5"
      Goto asrDeleteLoop
    asrDeleteDone:
  ${EndIf}

  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0

  ${If} ${FileExists} "$INSTDIR\locales\*.*"
    RMDir /r "$INSTDIR\locales"
  ${EndIf}

  ; 收尾：清掉上面删除失败留下的 error 标志，避免影响后续快捷方式/注册表/数据目录步骤；
  ; 非白名单内容（含 runtime、models、resources\glossary 与
  ; resources\pipeline\asr\courses.yaml 及其任何文件）一律原样保留。
  ClearErrors
!macroend

; 安装目录防呆：拒绝“非空且非 DubStudio 旧安装”的目录，避免 customInstall 的 icacls 误伤。
; 静默安装（/S）不经过目录页，不触发该校验。
; 本文件在 common.nsh 之前被 !include，顶层 Function 里 ${APP_EXECUTABLE_FILENAME} 尚未定义
; （宏体内的 ${...} 是延迟展开所以无碍，顶层代码是立即展开），故用等价写法 ${PRODUCT_FILENAME}.exe
; —— common.nsh:16 即 !define APP_EXECUTABLE_FILENAME "${PRODUCT_FILENAME}.exe"。
Function StudyHackDirUsable
  ; 输入 $R7 路径；输出 $R6 = 1 可用 / 0 不可用
  StrCpy $R6 0
  IfFileExists "$R7\${PRODUCT_FILENAME}.exe" usable unusable
usable:
  StrCpy $R6 1
  Return
unusable:
  ClearErrors
  FindFirst $R8 $R9 "$R7\*.*"
  IfErrors missing
  StrCmp $R9 "" empty
loop:
  StrCmp $R9 "." next
  StrCmp $R9 ".." next
  FindClose $R8
  StrCpy $R6 0
  Return
next:
  FindNext $R8 $R9
  Goto loop
empty:
  FindClose $R8
  StrCpy $R6 1
  Return
missing:
  StrCpy $R6 1
  Return
FunctionEnd

Function .onVerifyInstDir
  Push $R6
  Push $R7
  Push $R8
  Push $R9
  StrCpy $R7 "$INSTDIR"
  Call StudyHackDirUsable
  StrCmp $R6 "1" verifyDone
  StrCpy $R7 "$INSTDIR\${APP_FILENAME}"
  Call StudyHackDirUsable
  StrCmp $R6 "1" verifyDone
  MessageBox MB_ICONEXCLAMATION|MB_OK "所选目录包含其他文件，且不是 DubStudio 的旧安装。请选择一个空目录或新建目录后再继续。"
  Pop $R9
  Pop $R8
  Pop $R7
  Pop $R6
  Abort
verifyDone:
  Pop $R9
  Pop $R8
  Pop $R7
  Pop $R6
FunctionEnd
