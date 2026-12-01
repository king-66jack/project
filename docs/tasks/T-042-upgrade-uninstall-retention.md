# T-042 升级/卸载保留 runtime、models 与安装期写路径审计

> 2026-12-02 Lead 批准（选项 1/2 的落地收口）：runtime 与 models 已进入安装目录（T-039），必须保证升级/覆盖安装不重置它们、卸载不误删约 26G 环境；同时审计首装期间不向只读代码区写入。状态：**DONE**（2026-12-02 回填；自动验收 13 passed + 14 项 PASS，真实安装→卸载→重装复用为人工待办，见“验收记录”）；已在 T-040/T-041 之后、T-043 之前完成。

- **ID**：T-042
- **标题**：`customRemoveFiles` 保留 `runtime\`、`models\`；pip 缓存/日志/临时文件不落代码区，只读写入受控失败
- **负责 agent**：frontend（`web/desktop/installer.nsh` 卸载文件删除段）+ backend（`server/runtime_bootstrap.py` 的 pip 缓存目录与只读写入错误分类）；正式测试归 verify
- **改动边界**：只写 `web/desktop/installer.nsh`（`customRemoveFiles`/`customUnInstall`）与 `server/runtime_bootstrap.py`（缓存目录、日志/临时路径、`install_dir_readonly` 错误映射）。不得改 ACL 矩阵（T-038）、解析（T-040）、品牌（T-041）、`pipeline/`、`server/runner/*`、`web/src/`、`tests/`。
- **依赖**：T-044（`_pip` 已加 constraint，本卡只加缓存目录）；T-038（ACL 已就位）；T-039（目录落点）；T-040（安装态根解析）。
- **输入（4 项）**：`web/desktop/installer.nsh:11-27`（现有 `customInstall`/`customUnInstall`）；`server/runtime_bootstrap.py:693-700`（`_pip` 命令）、`:560-595`（log 路径与 venv 目录）、`:1244-1250`（模型根）；T-035 冻结契约 2（载荷清单）。
- **状态**：DONE（自动验收通过；真实 26G 安装→卸载→重装复用未执行）

## 断点（现状证据）

1. NSIS 默认卸载递归删除 `$INSTDIR`；`runtime`/`models` 现位于其下，卸载即丢 11G venv + 15G 模型，需覆盖删除宏。
2. `runtime_bootstrap.py:568` 日志已落 `runtime_root/logs`；但 pip 缓存仍走全局 `%LOCALAPPDATA%\pip\Cache`，真实安装会额外占用 C 盘且不受数据目录/安装盘预检约束。
3. 若任何步骤误写 `resources/`（代码区只读），当前只表现为裸 `PermissionError`，无法定位是“安装目录只读”还是别的问题。

## 冻结契约

1. **卸载保留（唯一口径）**：`customRemoveFiles` 只删除代码载荷（`resources\`、`app.asar`、`*.exe`/`*.dll`、`locales\`、`*.pak` 等非 runtime/models 内容），**保留** `$INSTDIR\runtime`、`$INSTDIR\models` 原样；卸载完成后目录可仅剩这两棵子树。不得迁移、复制、压缩或清空它们。
2. **升级保留**：覆盖安装/升级只替换代码载荷与 `resources/`，`runtime\`、`models\` 内的 venv、manifest、模型文件字节不变；哨兵文件保留。
3. **卸载提示**：卸载前可见文案说明“runtime 与 models 会保留在安装目录，约占 26G；如不需要请手动删除”，不提供自动删除按钮（与 T-040 ①“手动删除”口径一致）。
4. **写路径归属**：
   - venv、`logs/`、`cache/`、scoped pip 缓存 → `<安装目录>\runtime\...`；
   - 模型与 HF 临时/快照 → `<安装目录>\models\...`；
   - jobs/voices/settings → 数据目录/userData。
   `_pip` 增加 `--cache-dir <runtime_root>/cache/pip`，与 T-044 的 `--constraint` 并存，二者缺一不可。
5. **只读写入受控失败**：首装/下载/升级期间对 `resources\`（或其它非白名单目录）的写入尝试，必须被转换为 `BootstrapError(code="install_dir_readonly", message=<含目标绝对路径与“安装目录只读”>)` 并在 ③ 可见；不得吞掉、不得改写到别处、不得重试掩盖。
6. **不变量**：ACL 矩阵、解析优先级、品牌/内部标识、`ok` 定义、②/③/④ 状态机、令牌/进程树均不改；卸载仍以当前用户执行，不提升权限。

## 涉及文件（写边界）

1. `web/desktop/installer.nsh`：新增 `!macro customRemoveFiles`（按白名单删除，跳过 `runtime`、`models`）；`customUnInstall` 仅做权限收尾与提示，不再 `RMDir /r "$INSTDIR"` 整树。
2. `server/runtime_bootstrap.py`：`_pip` 增 `--cache-dir`；`venv`/临时目录/下载 staging 统一走 runtime/models 根；捕获 `PermissionError`/`OSError(EACCES)` 时映射 `install_dir_readonly`；日志与 plan 输出实际路径。
3. **允许新增测试**（归 verify 落 `tests/`）：`tests/server/test_t042_write_paths.py`、`tests/web/verify_t042_uninstall_keep.ps1`。

## 实现要点

1. `customRemoveFiles` 用显式 `Delete`/`RMDir` 清单，避免通配误删；先删文件再删空目录，`runtime`/`models` 永不进入删除清单。
2. 卸载器自身与 `Uninstall *.exe` 仍按 NSIS 常规清理；若因保留子树导致 `$INSTDIR` 非空，属预期，不报错。
3. `--cache-dir` 只影响本安装器发起的 pip；不得设全局 `PIP_CACHE_DIR` 污染开发环境。
4. 错误文案固定关键词“安装目录只读”，便于 ③ 与 verify 断言；错误码固定 `install_dir_readonly`。

## 验收（verify 落地；未执行不得计 PASS）

1. `powershell -NoProfile -File tests/web/verify_t042_uninstall_keep.ps1`
   - 安装 → 在 `runtime\probe.bin`、`models\probe.bin` 写哨兵并记录哈希 → 覆盖安装 → 哨兵哈希不变、`resources\` 版本变化。
   - 卸载 → 退出码 0；`$INSTDIR\runtime`、`$INSTDIR\models` 及哨兵仍存在；`resources\`、`app.asar` 已删除；快捷方式/开始菜单已清理；用户数据目录未被删。
   - 卸载后重装：`runtime`/`models` 被复用，③ 计划不重复下载已就绪模型（manifest 命中），不重新创建 venv（除非缺失）。
2. `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t042_write_paths.py`
   - `_pip` argv 同时含 `--constraint`（T-044）与 `--cache-dir <runtime>/cache/pip`；`--cache-dir` 目录在 runtime 根下。
   - 模拟对 `resources/server/x.py` 的写入失败：抛 `install_dir_readonly`，消息含目标路径与“安装目录只读”；日志写入 runtime 且不落 `resources`。
   - 模型 staging/临时文件路径均在 models 根下（不出现 `resources` 前缀）。
3. `npm --prefix web run desktop:build` 通过；安装器可正常卸载（人工复核一次）。
4. **人工（Lead）**：真实 26G 环境执行一次“安装→卸载→重装”，确认保留与复用；报告标注“人工/未执行”。

## 禁止事项

- 禁止卸载删除 `runtime`/`models`；禁止自动迁移/压缩/搬移；禁止把保留逻辑做成静默开关。
- 禁止全局 `PIP_CACHE_DIR`、禁止把缓存放回 `%LOCALAPPDATA%`、禁止写入 `resources/`。
- 禁止改 ACL、解析、品牌、通道/桥/env/存储键；禁止改 pipeline/runner；禁止本卡落盘 tests/；禁止编造卸载/复用证据。

## 开放问题

1. **卸载是否询问**：默认静默保留并提示；若 Lead 要“询问是否同时删除环境”，需新增 NSIS 页面并另批，本卡不做。
2. **残留目录的后续清理**：卸载后只剩两棵子树，用户手动删除即可；是否需要“打开安装目录”入口由 Lead 另定。

## 验收记录（architect 回填，2026-12-02）

**结论**：DONE（自动部分）；真实 26G“安装→卸载→重装”未执行、未计 PASS。

1. **自动验收（通过）**
   - `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t042_write_paths.py` → **13 passed**。覆盖：`_pip` argv 同时含 `--constraint`（T-044）与 `--cache-dir <runtime_root>/cache/pip`，缓存目录在 runtime 根下；对 `resources/server/x.py` 的写入失败映射为 `BootstrapError(code="install_dir_readonly")` 且消息含目标绝对路径与“安装目录只读”；日志写 runtime、不落 `resources`；模型 staging/临时文件均在 models 根下。
   - `powershell -NoProfile -File tests/web/verify_t042_uninstall_keep.ps1` → **14 项 PASS**。覆盖：安装后哨兵 → 覆盖安装哨兵哈希不变、`resources\` 版本变化；卸载退出码 0 且 `runtime`/`models` 与哨兵保留、`resources\`/`app.asar`/快捷方式清理、用户数据目录未被删。
2. **实现落点（事实）**
   - `web/desktop/installer.nsh`：新增 `!macro customRemoveFiles` 白名单删除，`customUnInstall` 不再整树 `RMDir /r`，并含卸载保留提示（约 26G，可手动删除）。
   - `server/runtime_bootstrap.py`：`_pip` 增 `--cache-dir <runtime_root>/cache/pip`；只读写入映射 `install_dir_readonly`（含绝对路径）。
3. **人工待办（未执行，不得计 PASS）**
   - 验收 4：真实 26G 环境执行一次“安装→卸载→重装”，确认 `runtime`/`models` 保留与复用（不重复下载已就绪模型、venv 不重建）。
