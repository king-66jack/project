# T-041 品牌与 appId：DubStudio 用户可见、内部标识不变

> 2026-12-02 Lead 批准（选项 4）：`appId` 改 `com.dubstudio.desktop`，接受与旧版并存；`studyhack:*` 通道、`studyHackDesktop` bridge、`STUDYHACK_*` env、`studyhack.last_job_id` 一律不改。状态：**DONE**（2026-12-02 回填；自动验收 6 passed + 39 项 PASS，真实打包启动与新旧并存为人工待办，见“验收记录”）；与 T-040 并行完成。
>
> **〔2026-12-02 收敛修订，本卡正文已改〕**原文“只改用户可见文本”收窄为**“只改用户可见文本与 `userData` 位置”**：`userData` 随品牌固定为 `<appData>\DubStudio`（Windows `%APPDATA%\DubStudio`），旧 `%APPDATA%\studyHack` **不读取、不迁移、不删除、不写入**，可手工删除；升级用户首次启动会重新走向导。依据：现行实现 `web/desktop/src/main.ts:145-152` 与本机装机实测（`%APPDATA%\DubStudio\{settings.json,onboarding.json}`）。

- **ID**：T-041
- **标题**：`appId=com.dubstudio.desktop`、产品名与界面文案统一 DubStudio；`userData` 随品牌改为 `%APPDATA%\DubStudio`，其余内部标识冻结
- **负责 agent**：frontend（`web/desktop/electron-builder.yml`、`web/desktop/src/main.ts` 窗口标题/`userData` 设定、`web/desktop/setup/{index.html,setup.js,setup.css}` 文案、`web/src/` 仅用户可见字符串）；正式测试归 verify
- **改动边界**：只写 `web/desktop/electron-builder.yml`、`web/desktop/src/main.ts`（`app.setPath('userData', ...)` 与窗口标题）、`web/desktop/setup/*` 文案、`web/desktop/assets/*` 中已存在的图标/名称引用、`web/src/` 中硬编码产品名的可见文案。不得改通道名/bridge/env/localStorage 键、`installer.nsh`、`server/`、`pipeline/`、逻辑与样式令牌、`tests/`。
- **依赖**：T-040（快照/①文案基线）；T-034 八+六通道与 `ok` 语义；T-028 令牌/ready-file；T-035 安装载荷。
- **输入（4 项）**：`web/desktop/electron-builder.yml:1-6,104,113-114`（appId/productName/copyright/artifact/短名）；`web/desktop/src/main.ts:55-57,145-152,176`（`PRODUCT_NAME` 常量、`app.setPath('userData', ...)`、默认数据目录）；`web/desktop/setup/index.html`（标题/文案）；`web/desktop/src/preload.ts`（bridge 名 `studyHackDesktop`，只读核对）。
- **状态**：DONE（自动验收通过；真实打包启动与新旧并存未执行）

## 断点（2026-12-02 作者时证据；当前现状以「迁移与旧目录语义」与验收为准）

1. `electron-builder.yml:1` `appId: com.studyhack.desktop`、`:2` `productName: studyHack`；`:80-83` 快捷方式/卸载名已是 `DubStudio`，品牌不一致。
2. `productName` 变更会改变 Electron 默认 `userData`（Windows 为 `%APPDATA%\<productName>`）。**2026-12-02 收敛已定**：显式固定为 `<appData>\DubStudio`，旧 `%APPDATA%\studyHack` 下的 `settings.json`/`onboarding.json` **不再读取**，属预期行为，不做迁移；`web/desktop/src/main.ts:145-148` 注释已写明该语义。
3. setup 页与部分可见文案仍出现 `studyHack`，与安装器 `DubStudio` 不一致。

## 冻结契约

1. **品牌（用户可见）**：`appId=com.dubstudio.desktop`；`productName=DubStudio`；窗口标题、setup 页标题/按钮/提示、安装目录默认名、卸载显示名、错误弹窗统一 `DubStudio`。`artifactName`/`shortcutName`/`uninstallDisplayName` 维持 `DubStudio`。
2. **userData 随品牌固定（2026-12-02 收敛修订）**：主进程在 `app.whenReady()` 前调用 `app.setPath('userData', path.join(app.getPath('appData'), PRODUCT_NAME))`，Windows 即 `%APPDATA%\DubStudio`（现行实现 `web/desktop/src/main.ts:145-152`）；`settings.json`、`onboarding.json` 与启动日志随之落新目录。旧 `%APPDATA%\studyHack` **不读取、不迁移、不删除、不写入**，可手工删除；升级用户首次启动会重新走向导（`onboarding.json` 不在旧目录读取），设置回到默认。`userData` **不再属于内部标识冻结项**。
3. **内部标识一律不改**：`studyhack:*` IPC 通道全部名称与 payload、`studyHackDesktop` preload bridge 及方法名、`STUDYHACK_*` 环境变量、`studyhack.last_job_id`、`resource/` 目录名、`schema_version`、ready-file 格式、令牌 cookie/头名。
4. **并存**：新 appId 与旧 `com.studyhack.desktop` 可同时安装；新安装/卸载不得修改旧安装目录、旧快捷方式或旧 `%APPDATA%\studyHack`（含旧 Electron 缓存目录），也不得把旧目录内容复制进新目录；`perMachine=false`、不提升权限不变。
5. **代码/资源命名不强制改**：`web/desktop/src` 文件名、`server/`、`pipeline/`、`tests/` 路径不改；本卡只改用户可见文本，以及 `appId`/`userData` 两处配置。
6. **不变量**：T-028 令牌、ready-file、sidecar 进程树清理、T-038 ACL、T-039 载荷/T-040 解析、`checksGate`/`ok` 全部不变。

## 迁移与旧目录语义（2026-12-02 装机实测口径）

1. **新位置（唯一写入点）**：`userData = %APPDATA%\DubStudio`；`settings.json`、`onboarding.json` 都在这里。实测 `C:\Users\<user>\AppData\Roaming\DubStudio\{settings.json,onboarding.json}`。
2. **旧目录**：`%APPDATA%\studyHack`（含旧版 Electron 缓存子目录）**不被读取、不被迁移、不被删除**；用户可手工删除，删除后不影响新版。
3. **升级用户可感知后果**：首次启动回到向导①（旧 `onboarding.json` 不读取）；旧 `settings.json` 中的 `data_directory` 不生效，数据目录回到默认 `<home>\DubStudio`（`main.ts:176`），旧数据目录下的 jobs/voices 需在向导①重新选择该目录才会被使用，应用不自动探测、不自动接管。
4. **文案上限**：只可提示“旧目录可手工删除”，不得出现“自动迁移/自动恢复旧设置/保留旧向导进度”的承诺。

## 涉及文件（写边界）

1. `web/desktop/electron-builder.yml`：`appId`/`productName`/`copyright` 用户可见串；`nsis` 段保持 `DubStudio`；注释同步。
2. `web/desktop/src/main.ts:145-152`：`app.setPath('userData', path.join(app.getPath('appData'), PRODUCT_NAME))`（`PRODUCT_NAME='DubStudio'`，见 `:55-57`；不得硬编码盘符）；默认数据目录 `:176` 同步为 `<home>\DubStudio`；`BrowserWindow` 标题 `DubStudio`。
3. `web/desktop/setup/index.html` + `setup.js`：可见 `studyHack` → `DubStudio`（含 ③ 失败文案；与 T-044 文案改动行不重叠，T-044 先行）。
4. `web/src/`：仅替换用户可见产品名（标题/页脚/alt 等），不得改 API/状态/样式令牌/本地存储键。
5. **允许新增测试**（归 verify 落 `tests/`）：`tests/web/verify_t041_brand.ps1`、`tests/web/test_t041_identifiers.py`（静态 grep 断言）。

## 实现要点

1. `userData` 目录名必须与 `electron-builder.yml` 的 `productName` 同源（`PRODUCT_NAME` 常量），并在启动日志打印一次 `userData=<path>` 便于验收；实测 2026-12-02 为 `C:\Users\<user>\AppData\Roaming\DubStudio`。
2. 窗口标题使用 `productName` 常量而非字面量重复；`preload`/通道字符串零改动（diff 必须为空）。
3. 图标/版权串如仍含旧名一并替换；`author`/`repository` 等非用户可见元数据可不动。

## 验收（verify 落地；未执行不得计 PASS）

1. `powershell -NoProfile -File tests/web/verify_t041_brand.ps1`
   - 构建产物 `resources/app.asar` 解包/`electron-builder` 元数据断言：`appId=com.dubstudio.desktop`、`productName=DubStudio`；exe `VersionInfo` 产品名为 `DubStudio`；安装器标题/快捷方式/卸载名均为 `DubStudio`。
   - 启动打包应用：日志 `userData=<...>\DubStudio`；首启生成 `%APPDATA%\DubStudio\settings.json` 与 `onboarding.json`；预置旧 `%APPDATA%\studyHack\{settings.json,onboarding.json}` **不被读取**（旧 `data_directory` 不生效、仍进向导①），且旧目录文件哈希与存在性不变。
   - 并存：旧版安装目录与快捷方式在安装/卸载新版后字节/存在性不变。
2. `server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/test_t041_identifiers.py`
   - 源码静态断言：`studyhack:` 通道清单、`studyHackDesktop`、`STUDYHACK_` 前缀、`studyhack.last_job_id` 出现次数与基线一致（零改动）。
     - **〔2026-12-02 口径修正，architect〕** `STUDYHACK_` 基线 **122** 的实测口径是“源码 **68** + `web/desktop/release` 旧产物 **54**”，只有把 release 副本计入才复现 122（`tests/web/test_t041_identifiers.py::test_studyhack_env_count_122_is_source_plus_release_artifact`；无 `release/win-unpacked` 时该用例 skip）。**源码树基线取 68**，断言零改动应对比 68，不得要求源码自身命中 122。
   - 可见文案断言：`web/desktop/setup/index.html`、`main.ts` 窗口标题不含 `studyHack`（大小写不敏感）。
3. `npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:build` 通过；`electron-builder.yml` 中 `nsis` 选项与 T-038 ACL 引用未变。
4. **人工（Lead）**：新旧两版并存安装、分别启动；报告标注“人工/未执行”。

## 禁止事项

- 禁止改通道名/bridge 名/`STUDYHACK_*` env/`studyhack.last_job_id`/cookie/头名/ready-file/资源目录名；禁止把 `userData` 指回 `%APPDATA%\studyHack`，禁止任何读取、迁移、复制、删除或写入旧目录（含旧 Electron 缓存）的代码。
- 禁止复制旧版代码或资源；禁止把 `web/desktop/src`、`server/`、`pipeline/` 重命名；禁止改业务逻辑、样式令牌、API。
- 禁止在文案里承诺旧数据迁移或旧设置/向导进度继承；禁止改 `installer.nsh` 与 ACL；禁止本卡落盘 tests/；禁止编造并存/打包证据。

## 开放问题

1. **`copyright` 署名**：默认改为 `Copyright © 2026 DubStudio contributors`；如 Lead 要求保留 studyHack 贡献者署名，可在实现时按 Lead 指示改回。
2. ~~**`%APPDATA%\DubStudio` 未来启用**~~ **已结案（2026-12-02）**：已启用，旧目录不读取、不迁移、可手工删除；若将来要从旧目录导入设置/向导状态，需另立卡并给导入/回滚方案。

## 验收记录（architect 回填，2026-12-02）

**结论**：DONE（自动部分）；真实打包启动与新旧并存未执行、未计 PASS。

1. **自动验收（通过）**
   - `server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/test_t041_identifiers.py` → **6 passed**。覆盖：`studyhack:` 通道清单、`studyHackDesktop`、`STUDYHACK_` 前缀（源码 68 / 含 release 122）、`studyhack.last_job_id` 零改动；可见文案不含 `studyHack`。
   - `powershell -NoProfile -File tests/web/verify_t041_brand.ps1` → **39 项 PASS**。覆盖：`appId=com.dubstudio.desktop`、`productName=DubStudio`、exe `VersionInfo`、`userData` 指向 `%APPDATA%\DubStudio`、旧 `%APPDATA%\studyHack` 不被读取/不被改写、并存目录与捷径不变等静态/构建产物断言。
2. **实现落点（事实）**
   - `web/desktop/electron-builder.yml`：`appId`/`productName`/`copyright`、nsis 名称。
   - `web/desktop/src/main.ts`：`PRODUCT_NAME='DubStudio'`、`app.setPath('userData', <appData>/DubStudio)`、窗口标题、默认数据目录 `<home>\DubStudio`。
   - `web/desktop/setup/*` 与 `web/src/` 仅用户可见名称。
3. **口径修正（已写入验收 2）**：`STUDYHACK_` 122 = 源码 68 + release 旧产物 54；源码基线 68。
4. **人工待办（未执行，不得计 PASS）**
   - 验收 4：真实打包应用启动、新旧两版并存安装与分别启动。
