# T-034 首次使用向导与进入前环境自检

> 2026-11-30 Lead 批准。状态：TODO；与 T-028 收口后并行（壳 + backend 自检脚本），排在 T-029 之前。

- **ID**：T-034
- **标题**：三步首次使用向导、进入工作台前自检、双阶段显式同意安装流
- **负责 agent**：frontend（Electron 主进程/preload/protocol 与 `setup/` 页面）+ backend（新增自检/安装脚本与 `server/desktop.py` 接线）；正式测试归 verify
- **改动边界**：只写 `web/desktop/src/main.ts`、`web/desktop/src/preload.ts`、`web/desktop/src/protocol.ts`、`web/desktop/setup/index.html`、`web/desktop/setup/setup.css`、`web/desktop/setup/setup.js`、新增 `server/desktop_check.py`、`server/desktop.py` 的必要接线；另允许在 `web/src/` **仅**新增工作台 rail 的“环境自检”入口（复用同一结果页与 `studyhack:setup:check` 通道，样式随现有组件，不改其它页面/状态/接口）；不得改 `server/api/`、`server/runner/`、`pipeline/`、`tests/`、环境或 lock；不得改 `web/desktop/electron-builder.yml` 的 `appId`/`productName`。
- **依赖**：T-028 桌面壳 DONE 基线（`settings.ts` 数据目录、`sidecar.ts` 进程树、ready 握手、令牌）；T-029 的 manifest/下载源未定，故本卡只交付“同意门 + 计划 + 流式进度 + 可重试”，下载 URL/SHA 标开放项。
- **输入（4 项）**：`docs/SPEC.md` §7（环境与生命周期）；`docs/DESIGN.md` §11.1/§11.2；`web/desktop/src/main.ts` + `web/desktop/src/protocol.ts`（现 `SetupSnapshot`/`DESKTOP_CHANNELS`/`setup` 流程）；`server/desktop.py`（CLI、ready 握手、健康/退出接线）。
- **状态**：TODO

## 零启动前提（2026-12-01 T-035 勘误，Lead 已定）

1. **终端用户不再自备源码树**：安装包自带瘦 CPython 3.12、ffmpeg/ffprobe 与 `server/`+`pipeline/` 纯源码（载荷清单与产物见 `docs/tasks/T-035-bundled-runtime-packaging.md`）。`STUDYHACK_PROJECT_ROOT` 与 `server/.venv/Scripts/python.exe` **不再是产品前提**，仅保留为开发者覆盖项（显式设置时优先，语义与优先级见 T-035 §7）。
2. **自检解释器**：第 5 条的 `server/desktop_check.py` 由**安装包内置 python** 执行，不是 `server/asr/.venv`；`python_runtime` 项因此要回答"内置 python 能否导入 server 依赖"。本卡验收命令里的 `server/asr/.venv/...` 只是开发机跑 pytest 的既有入口，产品路径以 T-035 为准。
3. **ffmpeg/ffprobe 取安装目录**：判定 `<install>/ffmpeg/bin/{ffmpeg,ffprobe}.exe`，**不读 `PATH`**；`PATH` 缺失不构成 FAIL。
4. **运行时与模型位置**：缺失依赖的运行时 venv 落在 `%APPDATA%\studyHack\runtime\{asr,tts}`（固定 `userData`，**不随数据目录**）；模型落 `<数据目录>/models/`；`<数据目录>/{jobs,voices}` 不变。本条替代 T-029 把 `runtime/` 放在数据目录下的分层（DESIGN §11.2 勘误另行待批）。
5. **模型默认 hf-mirror**：`HF_ENDPOINT=https://hf-mirror.com`；不得把官方直连写死为默认源，不得编造 SHA-256。
6. **执行器归属**：pip 安装、模型下载、磁盘预检的**执行器实现归 T-035/backend**；本卡只保留 UI、显式同意门、进度渲染与进入拦截流，第 6 条的"执行器接口"由 T-035 落地实现，第 7 条通道名与 payload 不变；本卡不再定义 URL/镜像/哈希。
7. 第 8 条"允许改 `web/src` 新增工作台 rail 自检入口"**维持不变**。

## 冻结契约

1. **既有桌面契约不动**：`appId=com.studyhack.desktop`、`productName=studyHack`、`userData` 路径、`settings.json`（`schema_version: 1` + `data_directory`）、bridge 名 `window.studyHackDesktop`、既有 8 个 `studyhack:setup:*` 通道名与语义（`get-state`/`choose-directory`/`use-directory`/`reopen`/`retry`/`open-data`/`quit`/`state-changed`）、令牌与 ready 握手、`GET /api/health` 只返回 `{"status":"ok"}` 全部保持。**可见显示名统一为 `DubStudio`（窗口标题、向导与自检页文案）**；打包 `productName` 不变。
2. **三步向导（首次）**：无完成标记时进入向导——①数据目录（复用 `settings.ts` 校验与 `use-directory`）②环境与资源自检（逐项 PASS/WARN/FAIL/UNKNOWN，WARN 不阻断）③安装/下载（**用户显式同意后**才执行）→ 写完成标记 → 启动 sidecar 进工作台。三步可回退，但第 ③ 步未通过前不得进入工作台。
3. **完成标记（已定：`userData`）**：写入 `%APPDATA%\studyHack\onboarding.json`（即 `app.getPath('userData')` 下；路径随 `userData` 冻结契约，**可改**但须 Lead 明示），字段 `schema_version:1`、`completed`、`completed_at`、`checks_digest`；不写入 `settings.json`、不写数据目录作业区；缺失/损坏/`checks_digest` 与当前必需项集合不符时按未完成处理并回向导对应步骤。
4. **每次进入前先自检（失败不允许跳过）**：每次启动（含从设置页/菜单重进工作台）先跑同一份自检；全部必需项 PASS/WARN 才加载工作台 URL；存在 FAIL（或必需项 UNKNOWN）则**拦住**并停在向导对应步骤，列出失败项、`detail` 与 `recovery`，且不启动 sidecar、不产生新作业。**不提供“跳过进入”**——UI 只给“重新检测”与“按指引修复”两条路径（与 Lead 要求一致）。
5. **自检项与状态**：由 sidecar Python 脚本 `server/desktop_check.py` 提供机器可读报告，每项 `{id, label, status: PASS|WARN|FAIL|UNKNOWN, required, detail, recovery}`（`WARN` 为本卡新增值：仅提示、**不阻断**），`id` 固定为 `python_runtime`（解释器与关键依赖可导入）、`ffmpeg`、`ffprobe`、`gpu`（NVIDIA 驱动/设备可见）、`vram`（显存下限）、`model_asr`、`model_tts`（文件存在与校验）、`ollama`（可选，外部服务）、`disk`（数据目录剩余空间）。报告含 `schema_version`、`generated_at`、`ok`。脚本**只读**：不加载模型、不写系统目录、不下载、不改 `PATH`/注册表/全局 pip。**判定阈值（Lead 默认值，可改）**：`vram` 按**总显存**——`total ≥ 8 GiB 且 free ≥ 6 GiB` → PASS；介于阈值之间 → WARN（**不阻断进入**）；低于 WARN 阈值（`total < 8 GiB` 或 `free < 6 GiB`）→ FAIL。`ollama` 固定 `required=false`，其 FAIL/WARN 只作提示、不影响 `ok` 与进入（FAIL 不阻断）。`ok = 无 required 项处于 FAIL 或 UNKNOWN`；`WARN` 不参与 `ok`。
6. **安装/下载执行门（下载源未定期间的交付形态）**：安装由脚本执行（模型下载、依赖安装到数据目录），必须经 IPC **显式同意**（`accepted=true` + `plan_id`）后才可启动；未同意时只返回只读计划。进度按步骤与百分比经 IPC 事件流式推送；失败必须醒目提示并给重试与文档指引；脚本只写用户数据目录，不得静默改动系统，不得在无同意时后台预取。**下载源/镜像/SHA-256 未定期间**（见开放问题 1）：本卡只交付“计划 + 同意门 + 进度 UI”，`install-start` 允许落到 `server/desktop_check.py` 内一个**显式执行器接口**（签名固定、当前返回 `blocked`/`UNKNOWN` 并附原因），不写死 URL、不实现静默回退源；接口就绪后仅替换实现，不改通道与 payload。
7. **新 IPC 通道（只新增，不复用/不改名）**：`studyhack:setup:check`（invoke → 自检报告）、`studyhack:setup:plan`（invoke → 只读安装计划）、`studyhack:setup:consent`（invoke，`{plan_id, accepted}`）、`studyhack:setup:install-start`（invoke，需有效同意 → `run_id`）、`studyhack:setup:install-cancel`（invoke，`{run_id}`）、`studyhack:setup:progress`（main→renderer 事件，`{run_id, step_id, step_index, step_total, phase: start|progress|done|error, percent, message}`）。通道名与 payload 冻结，实现阶段不得改名。
8. **常驻入口（已定：允许改 `web/src`）**：工作台侧保留“环境自检”入口，复用同一自检结果页与同一 `studyhack:setup:check` 通道；入口落在工作台 **rail**（左侧导航）并与壳层菜单入口并存，样式随现有 rail 组件，仅新增入口与结果页挂载，不改其它页面、状态管理与接口。
9. **显示名与文案**：向导/自检/安装失败文案使用 `DubStudio`；不得复制 YouDub-Desktop 代码或视觉。
10. **降级与可恢复**：sidecar 未就绪或自检脚本异常时状态为 `UNKNOWN` 而非 PASS；不得因自检超时静默放行；不得缓存上一次 PASS 结果绕过本次自检。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:build`。
   - 断言：`web/src` 与 `web/dist` 构建不回归；主进程/preload/protocol 与 `setup/` 新页面类型通过；新增 6 个 IPC 通道名与 payload 与第 7 条一致，既有 8 通道名未变；`appId`/`productName` 未变；bridge 仍为 `window.studyHackDesktop` 且原有方法签名不变。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_desktop_selfcheck_api.py`。
   - 断言：`desktop_check.py` 输出报告字段与 `id` 集合完整、`status` 只取 `PASS|WARN|FAIL|UNKNOWN` 四值；缺 ffmpeg/缺模型/显存低于阈值分别 FAIL，不可判定为 UNKNOWN 且 `ok=false`；`vram` 边界用例（总显存 ≥8 GiB 且 free ≥6 GiB → PASS；介于 → WARN 且 `ok`/进入不受影响）；自检只读（运行前后数据目录与系统目录文件哈希不变、无网络请求）；不加载模型；`ollama` 标 `required=false` 且其 FAIL 不使 `ok=false`。
3. 命令：`powershell -NoProfile -File tests/web/verify_t034_setup_wizard.ps1`。
   - 断言：清空 `%APPDATA%\studyHack\onboarding.json` 后启动进入三步向导，未点同意时计划只读且无安装进程/无下载文件；同意后进度事件按步骤+百分比到达 UI 并可见；人为让某必需项 FAIL 时拦回对应步骤、显示失败项与恢复指引、**无“跳过进入”按钮**、sidecar 未启动；完成标记写入后进入工作台；再次启动先自检，FAIL 时不加载工作台 URL；工作台 rail“环境自检”入口与壳层菜单入口均复用同一结果页；`vram` WARN 时不阻断进入；窗口标题与文案显示 `DubStudio`。
4. 命令：`powershell -NoProfile -File tests/web/verify_t028_desktop.ps1`，并执行 `server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：T-028 桌面/令牌/ready/进程树/Range/1 GiB 上传与 server 既有回归无失败；无残留 sidecar/FFmpeg/安装子进程；全量无失败（skip 不计通过）。

## 禁止事项

- 禁止改 `appId`/`productName`/`userData`/`settings.json` 结构/bridge 名/既有 `studyhack:setup:*` 通道；禁止把显示名改成新的英文产品名或复制 YouDub-Desktop 视觉。
- 禁止未同意就执行下载/安装、后台预取、静默写系统目录或 `PATH`/注册表、静默跳过自检、把 UNKNOWN 当 PASS。
- 禁止让自检加载 GPU 模型或改动数据目录内容；禁止改 `web/src/` 的其它页面/状态/接口（只允许新增 rail 自检入口与其结果页挂载）、`server/api/`、`server/runner/`、`pipeline/`、`tests/`、环境或 lock。
- 禁止提供“跳过进入”入口或任何等效放行开关；禁止把 WARN 当 FAIL 拦截。
- 禁止编造模型下载 URL/镜像/哈希；未定期间不得实现真实下载，只留执行器接口；收口证据齐全前不得标 DONE。

## 开放问题（Lead 默认值已填，标注“可改”；实现按默认值落地）

1. **模型下载源、镜像与 SHA-256 校验策略**：**真开放，待 Lead 定**。未定期第 ③ 步只交付“计划 + 同意门 + 进度 UI”，`install-start` 走执行器接口返回 `blocked`/`UNKNOWN`，不写死 URL、不编造哈希。
2. ~~显存口径/阈值~~ **已定（默认值，可改）**：按**总显存** `total ≥ 8 GiB 且 free ≥ 6 GiB` → PASS；介于 → WARN（不阻断）；低于 → FAIL。
3. ~~Ollama 是否必需~~ **已定**：可选，`required=false`，FAIL/WARN 均不影响进入。
4. ~~完成标记位置~~ **已定**：`userData`（`%APPDATA%\studyHack\onboarding.json`），随 `userData` 冻结契约。
5. ~~自检失败是否允许跳过~~ **已定**：不允许“跳过进入”，只提供“重新检测”与“按指引修复”。
6. ~~工作台内自检入口是否需改 `web/src`~~ **已定**：允许改 `web/src`，新增 rail 入口，样式随现有。
7. 仍可再议（不阻塞实现）：`vram` 阈值与“总显存/空闲”口径为默认值，Lead 可随时改数；`disk` 剩余空间下限本卡沿用现值，如需调整另说。
