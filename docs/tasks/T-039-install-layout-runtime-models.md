# T-039 运行时与模型根改落安装目录

> 2026-12-02 Lead 批准（选项 2）：`models` 与 `runtime` 并列放在 `<安装目录>` 下（即 `$INSTDIR\runtime`、`$INSTDIR\models`）。状态：**DONE**（2026-12-02 回填；自动验收 7 passed + 布局 9 项 PASS，真实安装盘落位为人工待办，见“验收记录”）；已按 T-044 → 本卡 → T-038 顺序完成。

- **ID**：T-039
- **标题**：安装载荷新增并列 `runtime\`、`models\` 目录，引导器改收 `--models-dir` 并把模型步骤写到该根
- **负责 agent**：frontend（`web/desktop/electron-builder.yml`、`web/desktop/installer.nsh` 仅创建目录部分）+ backend（`server/runtime_bootstrap.py` 的 `--models-dir`、plan/写入目标）；正式测试归 verify
- **改动边界**：只写 `web/desktop/electron-builder.yml`、`web/desktop/installer.nsh`（仅 `CreateDirectory` 两行，ACL 归 T-038）、`server/runtime_bootstrap.py`（仅 CLI 参数、`model_root`、plan 的 `models_root`/`writes` 分类与相关日志）。不得改 `web/desktop/src/*`（解析归 T-040）、`server/runner/*`、`server/api/*`、`pipeline/`、`web/src/`、`tests/`。
- **依赖**：T-044（流水线可确定性构建，先解除首装阻塞）；T-035 安装载荷与 `runtime-bootstrap` CLI 基线；T-036 `STUDYHACK_MODELS_DIR` 语义（本卡只改引导器落点，不改流水线读取）。
- **输入（4 项）**：`web/desktop/installer.nsh:8-15`（`customInstall`，安装目录唯一可写入口）；`web/desktop/electron-builder.yml:29-90`（extraResources 过滤）；`server/runtime_bootstrap.py:1840-1843,1871-1945,2106-2110`（`_step_target`/`build_plan`/CLI）；T-035 冻结契约 2/3。
- **状态**：DONE（自动验收通过；人工项未执行）

## 断点（现状证据）

1. `runtime_bootstrap.py:244-250` 默认运行时根为 `%APPDATA%\studyHack\runtime`，`:1203` 处模型根为 `<data_dir>/models`；新方案两者都在安装目录，且安装目录唯一可写子树就是这两处（T-038）。
2. `electron-builder.yml:29-90` 只分发 `resources/{server,pipeline,python,ffmpeg}`，安装目录无 `runtime/`、`models/`；`installer.nsh` 也未创建。
3. `server/runtime_bootstrap.py:2110` 仅有 `--data-dir`（注释为 models/voices root），无法把模型单独指向 `$INSTDIR\models` 而把 voices 留在数据目录。

## 冻结契约

1. **目录落点（唯一口径）**：安装态 `runtime` = `<安装目录>\runtime`，`models` = `<安装目录>\models`，二者并列；数据目录只保留 `jobs\`、`voices\`、`settings.json`（`settings.json` 仍在 userData，见 T-041）。开发态（源码树）默认路径不变。
2. **安装载荷**：`electron-builder.yml` 不把 `runtime/`、`models/` 打进 asar 或 `resources/`；两目录由安装器在文件复制后创建（`CreateDirectory`，升级已存在则跳过），创建失败 `Abort`。禁止用按目录名通配（如 `!**/models/**`）排除 server 载荷——该通配曾把 `server/tts/CosyVoice/third_party/Matcha-TTS/matcha/models`（纯 `.py` 包）剔出安装包，导致配音阶段 `ModuleNotFoundError: matcha.models`（`electron-builder.yml:41-44`、`:65` 已注明禁止）；权重不进 `resources/` 是靠 `extraResources` 不含 `from: ../models` 条目（`electron-builder.yml:29-90`）保证，不靠目录名通配。
3. **引导器参数**：`runtime_bootstrap.py` 新增 `--models-dir <path>`；显式提供时为**唯一**模型根；未提供时保持 `<data-dir>/models`（开发/兼容），不得静默改写到 `%APPDATA%`。
4. **plan 与写入分类**：`--plan-json` 输出新增 `models_root`（并附 `models_root_source=cli|data_dir`）；`model_asr`/`model_tts` 的 `writes` 标记改为 `"models_root"`（此前为 `data_directory`）；`runtime_root` 保持原键。计划随附 `data_directory` 与 `models_root` 两个独立路径，供 T-040/安装器分卷预检。
   - **〔2026-12-02 措辞修正，architect〕**本卡初版把 `default_voice` 也列入 `models_root`，与本卡验收 1「`default_voice` 仍 `writes=="data_directory"`」自相矛盾。按验收执行：plan **不输出** `default_voice` 步骤（`tests/server/test_t039_bootstrap_paths.py` 断言 `"default_voice" not in plan["steps"]`），默认音色目标仍为 `<data_directory>/voices`。以本修正为准，原“`default_voice` 改 `models_root`”表述作废。
5. **默认运行时根**：`default_runtime_root()` 保留 `%APPDATA%\studyHack\runtime`，仅作开发/CLI 缺省；安装态由前端**显式**传 `--runtime-root <安装目录>\runtime`（T-040），本卡不得让 bootstrap 自行猜安装目录。
6. **不变量**：venv 名称 `server/asr/tts`、pip 镜像与重试、manifest、HF 下载、`--data-dir` 下 voices/jobs 语义、`server_python()` 顺序均不改；不新增第四 venv。

## 涉及文件（写边界）

1. `web/desktop/installer.nsh`：`customInstall` 内仅新增 `CreateDirectory "$INSTDIR\runtime"`、`CreateDirectory "$INSTDIR\models"`（放在 ACL 之前，ACL 实现归 T-038）。
2. `web/desktop/electron-builder.yml`：注释与过滤核对（不得把两目录塞入 `resources`）；如需 `nsis.include` 保持现状。
3. `server/runtime_bootstrap.py`：`argparse` 增 `--models-dir`；`model_root()` 改为接受显式根；`_step_target`/plan `writes`/`models_root` 与日志；`--plan-json` 与 `--install` 同一路径来源。
4. **允许新增测试**（归 verify 落 `tests/`）：`tests/server/test_t039_bootstrap_paths.py`、`tests/web/verify_t039_layout.ps1`。

## 实现要点

1. `model_root(data_directory, models_dir=None)`：`models_dir` 优先；返回绝对路径并在 plan/日志中输出一次 `models root=<path> source=cli|data_dir`。
2. `_step_target` 的 runtime 分支不变；模型分支改为 `models_root / <repo_name>`，`default_voice` 仍落 `data_directory/voices`（不得把音色搬进 models）。
3. `writes` 枚举新增 `models_root`；不改变已有 `runtime_root`/`data_directory` 取值语义，前端按 `writes` 分卷预检（T-035 §8）继续可用。
4. 缺 `--models-dir` 且 `--data-dir` 缺失时沿用现有受控失败，不新增隐式默认。

## 验收（verify 落地；未执行不得计 PASS）

1. `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t039_bootstrap_paths.py`
   - `--plan-json --runtime-root X --models-dir Y --data-dir Z`：`runtime_root==X`、`models_root==Y`、模型步骤 `writes=="models_root"`、`default_voice` 仍 `writes=="data_directory"` 且目标 `Z/voices`。
   - 仅 `--data-dir Z`：`models_root==Z/models`（兼容默认，值完全相等，不允许二次猜）。
   - `--install` 的模型目标：monkeypatch 下载器，断言目标为 `Y/<repo_name>`，且 `X` 下只出现 venv/logs，`Z` 下只出现 voices/jobs 类目录。
   - 断言 `server_python()`、pip 参数、重试次数与 T-044 注入的 constraint 路径不受影响。
2. `powershell -NoProfile -File tests/web/verify_t039_layout.ps1`
   - 静默安装后 `$INSTDIR\runtime`、`$INSTDIR\models` 存在且为空；`resources\` 内不含 `runtime`/`models`；卸载/覆盖安装不删除哨兵（ACL 断言归 T-038）。
   - `npm --prefix web run desktop:build` 产物与 T-035 基线相比体积未因本卡增长（本卡无新增载荷）。
3. **人工（Lead）**：真实安装后两目录位于安装盘而非 C 盘用户目录；报告标注“人工/未执行”。

## 禁止事项

- 禁止把 `runtime/models` 放回数据目录或 `%APPDATA%`；禁止 bootstrap 自行探测安装目录；禁止静默回退旧落点。
- 禁止在 `resources/` 内创建或写入这两目录；禁止把模型/venv 打进安装包。
- 禁止改流水线模型读取（`STUDYHACK_MODELS_DIR` 归 T-036/T-040）、runner/api、src/、web/src/、tests/ 落盘；禁止编造安装/路径证据。

## 开放问题

1. **盘符切换后的旧数据**：安装目录换盘时 `models` 不随数据目录迁移，卸载/重装策略见 T-042；本卡不提供搬移命令。
2. **`writes` 新值兼容**：前端旧构建不识别 `models_root` 时按未知即报错还是按数据目录处理，由 T-040 在解析层统一；本卡只保证 plan 输出该值。

## 验收记录（architect 回填，2026-12-02）

**结论**：DONE（自动部分）；真实安装盘落位未执行、未计 PASS。

1. **自动验收（通过）**
   - `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t039_bootstrap_paths.py` → **7 passed**。覆盖：`--plan-json --runtime-root X --models-dir Y --data-dir Z` 时 `runtime_root==X`、`models_root==Y`、`models_root_source=="cli"`、`model_asr`/`model_tts` 步骤 `writes=="models_root"`；仅 `--data-dir Z` 时 `models_root==Z/models`、source=`data_dir`；`--install` 模型目标为 `Y/<repo_name>`；`default_voice` 在 plan 中不存在而目标仍为 `Z/voices`；`server_python()`/pip 参数/重试与 T-044 constraint 路径未受影响。
   - `powershell -NoProfile -File tests/web/verify_t039_layout.ps1` → **9 项 PASS**（静默安装后 `$INSTDIR\runtime`、`$INSTDIR\models` 就位、`resources\` 不含两目录、覆盖安装不删哨兵等）。
2. **实现落点（事实）**
   - `server/runtime_bootstrap.py`：新增 `--models-dir`；`model_root()` 显式根优先；plan 输出 `models_root`/`models_root_source`；模型步骤 `writes="models_root"`。
   - `web/desktop/installer.nsh`：`customInstall` 内 `CreateDirectory "$INSTDIR\runtime"`、`CreateDirectory "$INSTDIR\models"` 两行。
   - `web/desktop/electron-builder.yml`：仅核对过滤，未新增载荷。
3. **已知 INCONCLUSIVE / 口径**
   - plan 无 `default_voice` 步骤（见冻结契约 4 的措辞修正），卡内原 §4 与验收 1 矛盾已按验收执行。
4. **人工待办（未执行，不得计 PASS）**
   - 验收 3：真实安装后两目录位于安装盘而非 C 盘用户目录。
