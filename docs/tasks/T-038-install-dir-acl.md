# T-038 安装目录 ACL：runtime/、models/ 可写，其余只读

> 2026-12-02 Lead 批准（选项 1）：仅 `runtime\`、`models\` 对当前用户可写，代码与载荷保持只读。本卡只改安装器 ACL，不做目录布局决策（布局归 T-039）。状态：**DONE**（2026-12-02 回填；自动验收 **25 项 PASS**（判据拆分口径，原记 23 项已陈旧），标准用户真实安装写探针为人工待办，见“验收记录”）；已按 T-044 → T-039 → 本卡顺序完成。

- **ID**：T-038
- **标题**：NSIS 安装/升级 ACL 矩阵——`$INSTDIR` 只读、`$INSTDIR\runtime` 与 `$INSTDIR\models` 对 Users 可写
- **负责 agent**：frontend（`web/desktop/installer.nsh`）；正式测试归 verify
- **改动边界**：只写 `web/desktop/installer.nsh`。不得改 `web/desktop/src/*`、`web/desktop/electron-builder.yml`（品牌归 T-041、载荷归 T-039）、`server/`、`pipeline/`、`web/src/`、`tests/`、`docs/` 其它文件。
- **依赖**：T-039（安装目录含 `runtime\`、`models\` 两个并列子目录）；T-035 安装载荷基线；`perMachine=false`、`allowElevation=false`、`deleteAppDataOnUninstall=false` 不变。
- **输入（4 项）**：`web/desktop/installer.nsh:11-27`（`customInstall`/`customUnInstall` 现有 icacls）；`web/desktop/electron-builder.yml:70-83`（NSIS 选项）；T-035 冻结契约 2；T-039 冻结契约 1（目录位置）。
- **状态**：DONE（自动验收通过；人工写探针未执行）

## 断点（现状证据）

1. `installer.nsh:13-15` 对 `$INSTDIR` 执行 `/inheritance:r /grant:r Users:(OI)(CI)(RX)`，全树只读。
2. 新方案把 venv 与模型落到 `$INSTDIR\{runtime,models}`，标准用户在首装时 `mkdir`/pip/写模型将 `PermissionError`；必须在这两棵子树授予 Modify。
3. `installer.nsh:22-26` 卸载前把 Users 递归授予 `(M)`，若不调整会与“只读安装目录”表述冲突，需按新矩阵重写并保证卸载仍能删代码区。

## 冻结契约

1. **ACL 矩阵（唯一口径）**：
   - `$INSTDIR` 根：`/inheritance:r`；`*S-1-5-32-545`（Users）= `(OI)(CI)(RX)`；`*S-1-5-32-544`（Administrators）= `(OI)(CI)(F)`；`*S-1-5-18`（SYSTEM）= `(OI)(CI)(F)`。
   - `$INSTDIR\runtime`、`$INSTDIR\models`：对 Users 追加 `(OI)(CI)(M)`，并保持继承自根；除此之外**不得**放开任何目录。
   - 不授予 `(F)` 给 Users；不放开 `$INSTDIR\resources`（含 `server/`、`pipeline/`、`python/`、`ffmpeg/`、`app.asar`、`*.exe`）。
2. **执行顺序**：安装文件复制完成 → `CreateDirectory "$INSTDIR\runtime"`、`CreateDirectory "$INSTDIR\models"`（已存在则跳过，升级保留内容）→ 先设根 ACL，再对两棵子树 `icacls /grant:r`（含 `/T` 以修正升级前已存在的对象）。任一步 `Pop $0 != 0` 立即 `Abort "Could not secure the DubStudio installation directory."`，不得安装完成后才失败。
3. **升级幂等**：重新安装/覆盖安装必须重新套用矩阵且不删除、不重置 `runtime\`、`models\` 内任何文件；`/T` 只改 ACL，不改内容。
4. **卸载**：`customUnInstall` 的提权逻辑改为仅对代码区临时授予 Users 删除所需权限（或在 `customRemoveFiles` 中处理），`runtime\`、`models\` 的最终去留由 T-042 决定；本卡不得借卸载逻辑改动 T-042 的保留策略。
5. **无提权**：保持每用户安装、不请求管理员；ACL 由安装器以当前用户身份执行（`icacls` 对自有目录有效）。
6. **不得**改用 `takeown`、不得关闭继承后忘记恢复、不得把 `$INSTDIR` 整体设为可写、不得写注册表权限。

## 涉及文件（写边界）

1. `web/desktop/installer.nsh`：仅重写 `customInstall` 的 icacls 段并新增两个子目录创建；`customUnInstall` 调整为与新矩阵一致；保留目录防呆 `StudyHackDirUsable`/`.onVerifyInstDir` 逻辑与 `MUI_DIRECTORYPAGE_VERIFYONLEAVE`。
2. **允许新增测试**（归 verify 落 `tests/`，本卡不写）：`tests/web/verify_t038_install_acl.ps1`。

## 实现要点

1. icacls 行固定为三次调用（根、runtime、models）而非一次长命令，便于逐项断言与失败定位。
2. 子目录创建用 `CreateDirectory`，失败同样 `Abort` 并打印路径。
3. 升级场景 `icacls "$INSTDIR\runtime" /grant:r "*S-1-5-32-545:(OI)(CI)(M)" /T` 需容忍空目录。
4. 注释与 `DetailPrint` 改为“仅 runtime、models 可写，代码区保持只读”，不得再写“整目录只读”。

## 验收（verify 落地；未执行不得计 PASS）

1. `powershell -NoProfile -File tests/web/verify_t038_install_acl.ps1`
   - 静默安装到临时目录后解析 `icacls`：根 Users=`(RX)`、`runtime`/`models` Users 含 `(M)`、`resources` 与 `resources\server` 不含 Users `(M)`/`(F)`。
   - 写探针（当前用户）：在 `runtime\`、`models\` 创建并删除文件成功；在 `resources\server\` 创建文件返回 `Access denied`；`resources\app.asar`（或 `resources\python\python.exe`）写探针失败。
   - 覆盖安装：在 `runtime\probe.txt`、`models\probe.txt` 写哨兵 → 再次静默安装 → 两哨兵内容不变、ACL 仍含 `(M)`。
   - 卸载（在 T-042 落地前的基线）：卸载进程以 0 退出、代码区删除成功，不出现因 ACL 导致的残留或卡死；`runtime`/`models` 去留按当时实现记录，**不得**据此断言“已删除”。
2. **人工（Lead/非管理员账户）**：标准用户完成安装后，③ 首装能创建 venv/写模型；手工编辑 `resources\` 下文件被拒绝。报告标注“人工/未执行”，未执行不得计 PASS。
3. **构建不回归**：`npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:build` 通过，安装器可生成。

## 禁止事项

- 禁止放开 `$INSTDIR` 整树或 `resources/`；禁止给 Users `(F)`；禁止改用 `perMachine`/提升权限方案。
- 禁止删除、迁移、重置 `runtime/`、`models/` 既有内容；禁止把 T-042 的卸载保留策略提前实现。
- 禁止改 src/、electron-builder.yml、server/、pipeline/、tests/（测试由 verify 落盘）；禁止编造 ACL/写探针结果。

## 开放问题

1. **卸载删除范围**：本卡只保证“ACL 不阻塞卸载”，`runtime/models` 是否保留由 T-042 冻结；若 T-042 改为询问式，本卡 `customUnInstall` 仅提供删除代码区的权限基础。
2. **域/自定义账户组**：矩阵仅覆盖内置 Users/Administrators/System；企业域账户映射异常时以写探针失败可见为准，不扩展额外组。

## 验收记录（architect 回填，2026-12-02）

**结论**：DONE（自动部分）；人工写探针未执行、未计 PASS。

1. **自动验收（通过）**
   - 命令：`powershell -NoProfile -File tests/web/verify_t038_install_acl.ps1`
   - 结果：**25 项 PASS**。覆盖 ACL 矩阵（根 Users=`(RX)`、`runtime`/`models` Users 含 `(M)`、`resources` 与 `resources\server` 不含 Users `(M)`/`(F)`）、自动写探针、覆盖安装后哨兵不变与 ACL 幂等、卸载退出码与代码区删除。
   - **计数口径（2026-12-02 复验修正）**：原回填记 **23 项**已陈旧。脚本对卸载安全断言做了收窄/拆分，新增三条更细判据——禁止整树 `RMDir`、`RMDir` 目标不得落入 `runtime/models`、卸载白名单仅 `resources/locales`——合并入既有条目后计 **25 项**。属计数口径修正（判据更严），非放宽、非新增通过；以脚本实际输出 25 项为准。
   - **跨卡验证**：T-043 编排（`RESULT=PASS`）复跑本脚本后不再误报 T-038，两卡口径一致。
2. **实现落点（事实）**：`web/desktop/installer.nsh` 内三次 `icacls` 调用（根、`runtime`、`models`），`customUnInstall` 按新矩阵调整；失败即 `Abort`。
3. **人工待办（未执行，不得计 PASS）**
   - 验收 2：标准用户（非管理员账户）完成安装后 ③ 首装能创建 venv/写模型；手工编辑 `resources\` 下文件被拒绝。
