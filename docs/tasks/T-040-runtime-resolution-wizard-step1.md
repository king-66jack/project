# T-040 安装态 runtime/models 解析与向导①语义

> 2026-12-02 Lead 批准（选项 3/5）：`STUDYHACK_RUNTIME_ROOT` 仅在开发态（`!app.isPackaged`）生效，安装态固定 `<安装目录>\runtime`；旧数据只在①做只读提示，可手动删除，不迁移、不沿用。状态：**DONE**（2026-12-02 回填；自动验收 20 passed + 静态 32 项 PASS，CDP 6 项与真机安装态为人工待办，见“验收记录”与“验收后修复”）；与 T-041 并行完成。

- **ID**：T-040
- **标题**：安装态固定 runtime/models 根、env 仅开发态生效；① 改为只读展示运行时路径 + 旧数据只读提示
- **负责 agent**：frontend（`web/desktop/src/{runtime,main,sidecar,preload}.ts`、`web/desktop/setup/{setup.js,index.html}`）；backend 初始约定零改动（`server/runner/context.py`、`server/api/deps.py` 不得改）〔2026-12-02 偏差：验收后 P1/P2 修复实际改动了 `server/desktop.py`、`server/desktop_check.py`，见“验收后修复”〕；正式测试归 verify
- **改动边界**：只写上述 desktop src/setup 文件。不得改 `web/desktop/installer.nsh`、`electron-builder.yml`、`appId/productName`（T-041）、`server/`、`pipeline/`、`web/src/`、`tests/`。
- **依赖**：T-038（ACL 已放开两目录可写）；T-039（两目录就位、bootstrap 收 `--models-dir`）；T-034 向导三步与 `ok` 定义；T-036 解释器顺序（runtime→dev→missing）不变；T-037 ②放行规则保留。
- **输入（4 项）**：`web/desktop/src/runtime.ts:88-113`（现有两档解析）；`web/desktop/src/main.ts:289-303,767-790`（`requireRuntimeRoot()`、③完成分支）；`web/desktop/src/sidecar.ts:145-200`（env 注入）；`web/desktop/setup/setup.js:185-256` + `setup/index.html` ① 面板（`runtime_directory` 行）。
- **状态**：DONE（自动验收通过；CDP 与真机项未执行；含验收后 P1/P2 修复）

## 断点（现状证据）

1. `runtime.ts:88-113` 解析为 `STUDYHACK_RUNTIME_ROOT` → `%APPDATA%\studyHack\runtime` 两档，安装态可被环境变量改到任意盘。
2. `main.ts:289-303` 自检/计划/安装全走该根，未注入 `STUDYHACK_MODELS_DIR`；`sidecar.ts:171-181` 只注入项目/jobs/voices/token。
3. ① 存在可编辑运行时目录行（T-037 契约 3/6），与“安装态固定、只读”冲突；旧 `%APPDATA%\studyHack\runtime` 与旧数据目录未被只读提示覆盖。

## 冻结契约

1. **解析单一真源（只在 `runtime.ts`）**：
   - `app.isPackaged === true`：`runtimeRoot = path.join(path.dirname(app.getPath('exe')), 'runtime')`，`modelsRoot = ...\models`；**忽略** `STUDYHACK_RUNTIME_ROOT` 与 `settings.runtime_directory`，记录一条日志说明“安装态固定，env 已忽略”。
   - `app.isPackaged === false`：`STUDYHACK_RUNTIME_ROOT`（非空且绝对）→ 否则 `%APPDATA%\studyHack\runtime`（无 APPDATA 回退 `~/studyHack/runtime`）；`modelsRoot` 同理支持 `STUDYHACK_MODELS_DIR`，缺省 `<repo>/models`。
   - `settings.runtime_directory` 字段：读取容错（缺省/非法均不报错、不重置），**任何模式都不再消费**；不得因旧字段存在而失败。
2. **注入**：`sidecar.ts` 始终注入解析结果 `STUDYHACK_RUNTIME_ROOT` 与 `STUDYHACK_MODELS_DIR`（安装态即固定值；开发态尊重已有 env）；bootstrap/自检 argv 始终显式传 `--runtime-root`、`--models-dir`。python 侧不新增猜测（T-036 契约 1/2 的解释器顺序与 models 读取不变）。
3. **① 语义（取代 T-037 契约 3/6 与“不得位于安装目录内”规则）**：
   - 运行时目录：只读展示 `<安装目录>\runtime`（安装态）或解析结果（开发态），无“选择/编辑/恢复默认”控件；文案注明“固定在安装目录，仅 runtime 与 models 可写”。
   - 数据目录：保留现有可选择/校验（jobs、voices、settings 之外不落模型），校验规则不变。
   - 旧数据提示（只读）：检测到旧 `%APPDATA%\studyHack\runtime` 或旧数据目录中存在 `models/`、`jobs/`、`voices/` 时，列出绝对路径并提示“旧版本数据不会被迁移或沿用；如不需要可手动删除该目录”。**不提供删除按钮、不提供迁移、不自动接管/探测复用**；目录不存在则不显示该提示。
4. **③ 磁盘预检**：按 `writes` 分卷；`models_root` 计入安装目录所在卷，`data_directory` 单独统计，`runtime_root` 计入安装目录卷（与 T-039 plan 输出一致），不得再用数据目录代表模型卷。
5. **②/④ 不变**：`checksGate` 分类与 `ok` 定义、③完成后留在③重试、onboarding 写入条件、令牌/ready-file/进程树全部沿用 T-034/T-037 冻结语义；本卡不放宽任何 FAIL 为 PASS。
6. **冻结项**：`studyhack:*` 通道名、`studyHackDesktop` bridge、`STUDYHACK_*` 环境变量名、`studyhack.last_job_id`、`userData`、`appId`（T-041 前）均不改；`SetupSnapshot.wizard` 只做 additive 字段调整（`runtimeDirectorySource` 取值改为 `packaged|env|legacy_default`）。

## 涉及文件（写边界）

1. `web/desktop/src/runtime.ts`：`resolvePaths({isPackaged, exeDir, env, appDataDir})` 单一实现，返回 `{runtimeRoot, modelsRoot, runtimeSource, modelsSource}`；删除/停用 `settings.runtime_directory` 消费路径。
2. `web/desktop/src/sidecar.ts`：env 增两键，值唯一来自 `resolvePaths`。
3. `web/desktop/src/main.ts`：`requireRuntimeRoot()`/plan/install argv 改用解析结果并传 `--models-dir`；快照带只读 `runtimeDirectory` 与 source；③分卷统计接入 `models_root`；不改变 ②/③/④ 状态机。
4. `web/desktop/setup/{index.html,setup.js}`：① 运行时行改只读展示、移除选择/编辑控件；新增旧数据只读提示区；②/③ 渲染沿用 `checksGate`，不本地重算。
5. `web/desktop/src/preload.ts`：仅按新快照字段透传；不新增通道（`chooseRuntimeDirectory`/`useRuntimeDirectory` 保留但 ① 不再调用）。
6. **允许新增测试**（归 verify 落 `tests/`）：`tests/server/test_t040_path_resolution.py`（node 侧）、`tests/web/verify_t040_wizard_step1.ps1`。

## 实现要点

1. `isPackaged` 必须由主进程读取 `app.isPackaged` 后传入纯函数，禁止在渲染层判断。
2. 安装态忽略 env 时必须可见（日志 + ① 一行说明），不得静默；dev 相对路径 env 仍明确失败。
3. 旧数据提示最多列 3 条路径，路径做 HTML 转义；不计算大小、不扫描深层子目录，避免①卡顿。
4. `runtimeDirectorySource` 只允许 `packaged|env|legacy_default`；③ plan 断言 `plan.runtime_root===解析值`、`plan.models_root===解析值`。

## 验收（verify 落地；未执行不得计 PASS）

1. `powershell -NoProfile -File tests/web/verify_t040_wizard_step1.ps1`（CDP 驱动 setup 页）
   - 安装态（打包启动）：① 运行时路径只读且等于 `<exeDir>\runtime`，无选择/编辑控件；设置 `STUDYHACK_RUNTIME_ROOT=<临时根>` 后路径不变且出现“已忽略”说明。
   - 旧数据：预置 `%APPDATA%\studyHack\runtime` 与旧数据目录 `models/jobs/voices` → ① 显示只读提示与路径，**无**删除/迁移按钮；删除目录后提示消失。
   - 数据目录仍可改，非法值报错语义不变；`checksGate` 与 `ok` 行为与 T-037 基线逐项一致（可安装 FAIL 放行、❹ 仍须 `ok`）。
2. `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t040_path_resolution.py`
   - 先 `npm --prefix web run desktop:compile`，`node` 加载 `web/build/runtime.js`：`isPackaged=true` 且 env 设值 → 返回 `<exeDir>\runtime`/`<exeDir>\models`、source=`packaged`；`isPackaged=false` + env → source=`env`；dev 无 env → `legacy_default`；相对 env → 明确错误；非法 `settings.runtime_directory` → 不抛错、不采用。
   - 断言 sidecar env 对象与四处路径（plan `runtime_root`、`--runtime-root`、`--models-dir`、sidecar env）完全相等。
3. `npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:compile` 通过；`appId`/`productName`/`userData`/通道名未变（T-041 前基线）。
4. **人工（Lead）**：真机安装态确认 ① 只读、旧数据提示、③ 装到安装目录；报告标注“人工/未执行”。

## 禁止事项

- 禁止安装态回退 `%APPDATA%\studyHack\runtime` 或数据目录；禁止第二处拼 runtime/models 路径；禁止 python 侧读 `settings.json` 自猜。
- 禁止迁移/删除/接管旧数据；禁止自动探测旧 runtime 后继续使用；禁止提供“沿用旧数据”开关。
- 禁止把可安装类 FAIL 当 PASS、放行非安装类 FAIL 或 UNKNOWN；禁止改 `appId`/`productName`/`userData`/通道/环境变量名/`studyhack.last_job_id`。
- 禁止改 server/、pipeline/、web/src/、installer.nsh、electron-builder.yml；禁止本卡落盘 tests/；禁止编造 CDP/人工结果。
  - 〔2026-12-02 已知偏差〕P1 验收后修复实际改了 `server/desktop.py`、`server/desktop_check.py`（见“验收后修复”），“backend 零改动”不再是本卡事实；其余禁止项仍有效。该偏差不扩展到 `server/runner/*`、`server/api/*`。

## 开放问题

1. **开发态 models 缺省**：源码树继续 `<repo>/models`；若 Lead 希望开发态也统一到安装目录，需另立卡，本卡不改。
2. **旧数据大小提示**：默认只列路径不算体积（避免①阻塞）；如需“占用 xG”由 Lead 另定。

## 验收记录（architect 回填，2026-12-02）

**结论**：DONE（自动部分）；CDP 交互 6 项与真机安装态未执行、未计 PASS。

1. **自动验收（通过）**
   - `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t040_path_resolution.py` → **20 passed**。覆盖：`isPackaged=true` 且 env 设值 → `<exeDir>\runtime`/`<exeDir>\models`、source=`packaged`（env 被忽略）；`isPackaged=false` + env → `env`；dev 无 env → `legacy_default`；相对 env → 明确错误；非法 `settings.runtime_directory` → 不抛错、不采用；sidecar env 与 plan `runtime_root`/`--runtime-root`/`--models-dir` 四处一致。
   - `powershell -NoProfile -File tests/web/verify_t040_wizard_step1.ps1` → 静态断言 **32 项 PASS**；同一脚本的 CDP 交互部分 **6 项** 未执行（人工待办）。
   - `npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:compile` 通过（结论见 TASKS 回填条）。
2. **实现落点（事实）**
   - `web/desktop/src/runtime.ts`：唯一 `resolvePaths`，安装态固定 `<exeDir>\runtime|models` 且忽略 env，开发态 env/legacy_default。
   - `web/desktop/setup/{index.html,setup.js}`：① 运行时只读展示、旧数据仅只读提示（无删除/迁移按钮）。
3. **人工待办（未执行，不得计 PASS）**
   - 验收 1 的 CDP 6 项（打包启动后 ① 只读与“已忽略”说明、旧数据提示出现/消失、数据目录校验与 `checksGate` 逐项一致）。
   - 验收 4：真机安装态确认 ① 只读、旧数据提示、③ 装到安装目录。

## 验收后修复（2026-12-02，验收中暴露，已实现并回归）

**动机**：`test_t040_path_resolution.py` / 验收 1 要求 plan 的 `models_root` 等于解析值，但服务端 `-m desktop` 的 CLI 尚未转发 `--models-dir`，导致 plan 只能给出服务端自己的模型根（`models_root != <exeDir>\models`）；同时安装(argv)与自检/计划(argv)降级口径不一致，安装路径可能在未降级时硬失败。这与本卡“backend 零改动”的初始边界冲突，属**已知偏差**。

1. **P1（backend 模型根转发与查找优先级）**
   - 文件：`server/desktop.py`（`--models-dir` 参数 + 转发给 `desktop_check`）、`server/desktop_check.py`（`_model_candidates`/`_resolve_model_dir`/`_check_models` 增 `models_dir` 优先候选，`--models-dir` 缺省保持原回退）。
   - 效果：plan 输出 `models_root=<exeDir>\models`（Y）。
   - 证据：`tests/server/test_t040_path_resolution.py` 通过；plan 断言 `models_root=Y`。
2. **P2（frontend 降级封装统一）**
   - 文件：`web/desktop/src/main.ts`：新增 `pathArguments` 与唯一降级判据（argparse 明确拒绝 `--models-dir` 时去掉该参数），自检/计划/流式安装共用；安装路径不再单独维护一套参数降级。
   - 效果：install 与 check/plan 使用同一参数与同一降级策略，警告只打印一次。
3. **回归**：`tests/server/test_t040_path_resolution.py` 与 T-037 相关用例改写后合计 **41 passed**（口径为这两组用例一并运行的结果；精确分组数以实际命令为准，未单独拆分统计）。
