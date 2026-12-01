# T-043 安装态端到端重装与验收

> 2026-12-02 Lead 批准：T-038～T-042 全部收口后的最终门禁。状态：**DONE（自动化；人工待办）**（2026-12-02 复验回填：`tests/web/verify_t043_end_to_end.ps1` 与 `tests/server/test_t043_consistency.py` 已落盘，一致性 **12 passed**、编排 **RESULT=PASS**（7 项 MANUAL 未执行、build 默认 SKIP）、载荷核验 7 项 PASS；结论“自动化 GO，人工待办”，见“验收记录”）。跑模型/真实 26G 安装为 Lead 手跑，verify 只做可自动化部分并如实标注。

- **ID**：T-043
- **标题**：新 appId 构建在干净环境完成“安装→①只读→③装环境/模型→30s smoke→卸载保留→并存旧版”验收
- **负责 agent**：verify（`tests/`）；人工与真机步骤由 Lead 执行；实现 agent 不参与
- **改动边界**：verify 只写 `tests/` 新增验收脚本与用例；验收结论由 architect 回填本卡（verify 不写 `docs/`）。不得改 `web/`、`server/`、`pipeline/`。
- **依赖**：T-038、T-039、T-040、T-041、T-042 全部 DONE；T-044 已 DONE（首装 pip 可确定性通过）；T-034/T-035/T-036/T-037 基线（②放行、③重试、解释器/models 解析、向导门禁）。
- **输入（4 项）**：`tests/web/verify_t038_install_acl.ps1`、`verify_t039_layout.ps1`、`verify_t040_wizard_step1.ps1`、`verify_t041_brand.ps1`、`verify_t042_uninstall_keep.ps1`（复用，不复制实现）；T-043 只新增编排与端到端断言。
- **状态**：DONE（自动化；人工待办）——自动门禁通过，人工 7 项未执行、不计 PASS

## 断点（现状证据）

1. 各卡验收均为单点断言，缺少“同一安装实例上串起 ACL→①→③→smoke→卸载→并存”的端到端证据；单点 PASS 不能证明组合可用。
2. 安装目录、runtime、models、品牌、userData 五项同时变更，任一处回退都可能只在完整流程暴露。

## 冻结契约

1. **编排顺序**：构建（typecheck/build/desktop:build）→ 静默安装到临时目录 → T-038 ACL 断言 → T-039 目录断言 → 启动 setup（T-040 ①只读 + 旧数据提示）→ ②门禁（T-037 ②放行规则不变）→ ③真实/注入安装 → ④进工作台 → 30s smoke → 卸载保留（T-042）→ 重装复用 → 与旧版并存启动。
2. **环境口径**：自动化部分使用临时目录 + 注入/dry-run 执行器与 junction 复用既有 venv/模型；**不得**伪造 26G 下载或伪造模型就绪。真实 26G 首装、真实 GPU 模型与 30s 成片为人工步骤（Lead 执行），报告必须标“人工/未执行”，未执行不得计 PASS。
3. **验收判据**：
   - 标准用户可在 `<安装目录>\runtime`、`models` 写入；`resources\` 写入被拒（T-038）。
   - `plan.runtime_root`/`plan.models_root`/`--runtime-root`/`--models-dir`/sidecar env 四处一致且均在安装目录下（T-039/T-040）。
   - ① 无 runtime 目录选择控件、旧数据仅只读提示、不迁移（T-040）；② 可安装类 FAIL 放行、非安装类 FAIL/UNKNOWN 阻断、`ok` 定义不变（T-037 保留章节）。
   - 品牌 `DubStudio`、`appId=com.dubstudio.desktop`，`userData`=`%APPDATA%\DubStudio` 且旧 `%APPDATA%\studyHack` 不被读取/不被改写（2026-12-02 收敛修订，T-041），内部标识零改动（T-041）。
   - 卸载保留 runtime/models，重装复用不重下（T-042）。
   - 首装 pip 全程带 constraint，失败信息可见包名（T-044）。
4. **失败即 BLOCKED**：任一环节失败记录实际错误与所在卡，不得跨卡“以测试通过代替”或降级为 warning；不得跳过卸载/重装。
5. **不变量**：不改任何业务代码/配置/环境/lock；不提交 git；不新增报告文件。

## 涉及文件（写边界）

1. 新增 `tests/web/verify_t043_end_to_end.ps1`：编排上述命令与断言，输出逐项 PASS/FAIL/人工待办 清单。
2. 新增 `tests/server/test_t043_consistency.py`：静态一致性——`electron-builder.yml` appId/productName、`runtime_bootstrap` 参数、`desktop_check` 9 项 id/status、通道清单；防止各卡单独改动后互相漂移。
3. 本卡“验收记录”小节由 architect 在 verify 回报后回填（命令、日期、结果、人工项状态）；verify 不落 `docs/`。

## 实现要点

1. 复用既有 PS1 断言函数，端到端脚本只做顺序与退出码聚合，避免两套断言口径。
2. 临时安装目录、临时数据目录、临时 runtime 全部 `finally` 清理；失败时保留现场目录并打印路径。
3. 人工项用结构化清单输出（含“26G 首装/30s smoke/新旧并存/标准用户写探针”），供 Lead 逐项勾选回填本卡。

## 验收（本卡自身）

1. `powershell -NoProfile -File tests/web/verify_t043_end_to_end.ps1` 退出码 0，输出含各卡断言与人工待办清单；任一步失败退出非 0 并指向责任卡。
2. `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t043_consistency.py` 通过；静态断言覆盖 appId/品牌、路径参数、9 项检查、通道/桥/env 名单。
3. **人工（Lead）**：干净 Windows 标准用户完成真实 26G 首装 + 30s 真实 smoke（ASR→翻译→TTS→compress→render 四产物齐全）+ 卸载保留 + 重装复用 + 与 `com.studyhack.desktop` 旧版并存启动；回填本卡“验收记录”，未执行项保持“人工待办”，不得计 PASS。

## 禁止事项

- 禁止以单卡测试通过代替端到端；禁止伪造 26G 安装、模型就绪、GPU 卸载或 30s 成片证据。
- 禁止为通过验收改实现代码/配置/环境；禁止跳过卸载或重装步骤；禁止复制 5G venv 冒充 junction。
- 禁止新建报告/汇总 Markdown；结论回报 Lead，由 architect 回填本卡；禁止提交 git。

## 开放问题

1. **旧版并存矩阵**：默认只验“新版安装/卸载不影响旧版目录与快捷方式”；双向启动互不影响需 Lead 提供旧版安装包，未提供时记为人工待办。
2. **30s smoke 复用时点**：T-044 修复后首装才能稳定构建 whisper，若 T-044 仍 FAIL 则本卡 BLOCKED，不得降级为跳过。

## 验收记录（architect 回填）

### 一、首次回填（2026-12-02，脚本未落盘）

**结论**：IN_PROGRESS。依赖 T-044、T-039、T-038、T-040、T-041、T-042 均已 DONE（自动部分），T-037 保留章节（②放行、③留③重试）未被取代；但 `tests/web/verify_t043_end_to_end.ps1`、`tests/server/test_t043_consistency.py` 当时不在 `tests/`，本卡验收 1、2 无执行记录。

### 二、复验（2026-12-02，脚本已落盘并实跑）

**结论**：**DONE（自动化；人工待办）**——自动化 GO，人工待办。人工项零执行、未计 PASS。

1. **脚本路径（已落盘）**：`tests/web/verify_t043_end_to_end.ps1`、`tests/server/test_t043_consistency.py`。
2. **一致性检查**：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t043_consistency.py` → **12 passed**（覆盖 `electron-builder.yml` appId/productName、`runtime_bootstrap` 参数、`desktop_check` 9 项 id/status、通道/桥/env 名单，防止各卡单独改动后漂移）。
3. **编排实跑**：`powershell -NoProfile -File tests/web/verify_t043_end_to_end.ps1` → **RESULT=PASS**；7 项 MANUAL 明示未执行；build 步骤默认 SKIP（未在编排内重复打包）。
4. **重打包**：`npm --prefix web run desktop:build` → exit 0，耗时 242 秒；产物 `web/desktop/release/DubStudio-0.1.0-x64-setup.exe`，209.3 MiB（219,417,890 B），mtime 2026-12-01 02:58:53，SHA256 `434983F482E80F5CA74F155326F22C703B105A4A9569F73A75244DE83BFC008F`。
5. **载荷核验 7 项 PASS**：
   - ① `resources/server/runtime_constraints.txt` = 14 B，内容 `setuptools<81\n`；
   - ② `Matcha-TTS/matcha/models` 84 K，8 个 `.py`；
   - ③ `resources` 顶层无 `runtime`/`models` 目录；
   - ④ `server/`、`pipeline/` 无 `.venv`、`__pycache__`、`*_work*`、`tests`；
   - ⑤ `pipeline/` 关键脚本齐全；
   - ⑥ 品牌载荷：`DubStudio.exe` ProductName/FileDescription=`DubStudio`，`app.asar` APP_ID=`com.dubstudio.desktop`（旧 appId 出现 0 次）；
   - ⑦ 安装器文件存在。
6. **跨卡联动修正**：T-038 脚本断言收窄后 **25 项 PASS**（原 23 项为粗粒度合并判据，拆出“禁整树 RMDir”“RMDir 目标不得落入 runtime/models”“白名单仅 resources/locales”三条更细判据，属计数口径修正），T-043 编排不再误报 T-038。
7. **人工待办（未执行，不得计 PASS）**：真实 26G 首装；① 真机安装态；③ 真实安装（真实 venv/pip/models，非注入）；30s 真实 smoke 四产物齐全（ASR→翻译→TTS→compress→render）；卸载保留 `runtime`/`models` 与重装复用不重下；与 `com.studyhack.desktop` 旧版并存启动；标准用户对 `resources\` 写探针被拒。
8. **遗留（仅报告，不入契约、不改代码）**：旧 `release/studyHack-0.1.0-x64-setup.exe` 未删除；exe CompanyName 仍为 GitHub, Inc.（未设 company，不在契约）；`create-icon.mjs` 日志文案仍为旧名；9 个 `.git*` 元数据进入载荷；`python/` 载荷含 16.6 MB `__pycache__`（设计内）。
