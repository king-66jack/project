# T-036 安装态运行时解析与流水线模型目录接线

> 2026-12-02 Lead 定案（断点由 explorer 核实，直接引用不重探）。状态：TODO；串行依赖 T-035（runtime 三 venv 落点）收口；只做“解析 + 注入 + 启动前失败”，不碰下载与安装。跑模型的验证独占 GPU，归 Lead 手跑。
>
> **〔2026-12-02 T-040 取代〕**本卡契约 1/2 中 `STUDYHACK_RUNTIME_ROOT`/`STUDYHACK_MODELS_DIR` 的“安装态可覆盖、根在 `%APPDATA%` 或数据目录”已失效：安装态固定 `<安装目录>\{runtime,models}`，env 仅开发态生效；解释器 runtime→dev→missing 顺序与 models env 唯一权威语义不变。见 `docs/tasks/T-040-runtime-resolution-wizard-step1.md`。
>
> **〔2026-12-02 T-041 澄清〕**契约 1 第 1 目与契约 2 的 legacy 兜底 `%APPDATA%\studyHack\runtime` 是**字面旧目录名**（`runtime.ts` 的 `APP_DIRECTORY_NAME='studyHack'`），不是由 `userData` 派生；T-041 把 `userData` 改为 `%APPDATA%\DubStudio` 后该兜底**不变**（仅开发态/旧机器档），不得把兜底改成 `<userData>\runtime`。契约 1 第 1 目的安装态语义仍以 T-040 为准。

- **ID**：T-036
- **标题**：安装态按 `%APPDATA%\studyHack\runtime` 解析 asr/tts 解释器、用 `STUDYHACK_MODELS_DIR` 统一模型根，并在任务启动前硬失败
- **负责 agent**：backend（`server/runner/{context,runner}.py`、`server/api/deps.py`、`server/app.py` 最小接线、`pipeline/asr/inference.py`、`pipeline/subtitle_to_audio.py` 模型目录读取处）+ frontend（`web/desktop/src/sidecar.ts` 环境注入）；正式测试归 verify
- **依赖**：T-035 冻结契约 1/4/7（`runtime\{server,asr,tts}` 布局、`STUDYHACK_RUNTIME_ROOT` 语义、模型落 `<数据目录>/models`）；T-034 DONE 基线（自检报告可被引用）；T-028 令牌/ready 握手不动。**〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**所引 T-035 契约 1/4/7 已更新：`runtime\server` 降为可选隔离环境、sidecar 改为 `runtime\server`（若存在）→ 内置 Python；本卡依赖其中 asr/tts 落点、`STUDYHACK_RUNTIME_ROOT` 语义与模型目录口径**不变**。
- **输入（4 项）**：T-035 冻结契约 1/4/7；T-034 冻结契约 5/10；`server/runner/context.py:29-100` + `server/runner/runner.py:469-480,805-835`；`web/desktop/src/sidecar.ts:145-200`
- **状态**：TODO

## 断点（现状证据，不推翻）

1. `server/runner/context.py:29-31,62-69`：`VENV_RELATIVE` 硬编码 `server/{asr,tts}/.venv`，`venv_python()` 缺失时**仍返回**该路径（由 preflight 报缺）；安装态 `resources/` 下没有 `server/asr/.venv`。
2. `server/runner/stages.py:71-72,116,149,179,243,306,379`：脚本一律用 `<repo_root>/...` 绝对路径 —— **保留**，安装态 `repo_root=resources` 正确；`server/runner/process.py:33-58` 子进程只继承 `os.environ`，无 PYTHONPATH 注入（不新增）。
3. `web/desktop/src/sidecar.ts:171-181` 只注入 `STUDYHACK_PROJECT_ROOT/JOBS/VOICES/TOKEN/HF_ENDPOINT`；`server/api/deps.py:55-74` 仅在 `project_root` 显式时构造 `RunnerSettings`，否则用默认；`server/app.py:79-81` 的 `start_runner()` 把 preflight 问题**只记 WARNING**；`runner.py:469-480` preflight 只查路径存在，`runner.py` 无“启动前失败”路径 → 任务一旦入队直接 Popen 崩。
4. 模型：引导器下到 `<data_dir>/models`（`server/runtime_bootstrap.py:842-843,1260`），流水线读死 `<repo_root>/models`（`pipeline/asr/inference.py:5-7,19-22`、`pipeline/subtitle_to_audio.py:62,1193`）→ 安装态 `resources/models` 不存在，ASR/TTS 必然报模型缺失。
5. runtime 布局：`%APPDATA%\studyHack\runtime\{server,asr,tts}`（`runtime_bootstrap.py:193` 已读 `STUDYHACK_RUNTIME_ROOT`）；`web/desktop/src/runtime.ts:197-224` 只接 sidecar→`runtime\server`，asr/tts 无人接。**〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**其中"sidecar→`runtime\server`"已由 T-035 契约 7 改为 `runtime\server`（若存在）→ 内置 Python；本断点仍然成立的部分是 **asr/tts 无人接线**（缺则不报错预留、任务入队即崩），本卡照旧只解决这一半。

## 冻结契约

1. **解释器解析顺序（asr/tts 共用一套，写死）**：
   1. `STUDYHACK_RUNTIME_ROOT`（非空时）否则 `%APPDATA%\studyHack\runtime`（无 APPDATA 回退 `~/studyHack/runtime`），取 `<runtime_root>/{asr|tts}/Scripts/python.exe`（POSIX 为 `bin/python`）；
   2. 该文件不存在 → 回退 `<repo_root>/server/{asr|tts}/.venv/Scripts/python.exe`（**仅开发者源码树**）；
   3. 两者都缺 → 该 venv 标记 `missing`，preflight 明确失败并报“环境未安装，请运行环境自检”（附目标路径）。
   - **禁止静默用其它解释器**：不得回退内置瘦 python、`runtime\server`、系统 python；不做导入探测（存在即用，探测 5G venv 太慢）。
   - **〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**本序**只管 asr/tts/media**。sidecar 自身解释器归 T-035 契约 7（`runtime\server`（若存在）→ 内置 Python），本卡不接管、不改其顺序；内置 Python 虽已预装 fastapi 等轻依赖，**仍不得**作 asr/tts/media 解释器（无 torch），"禁止回退内置瘦 python"一条对本卡继续有效。
   - `media_python` 跟随 `asr` 的解析结果（不新增第四 venv；`server` venv 不承接 media，见开放问题 2）。
2. **模型目录（新增 env，写死优先级）**：`STUDYHACK_MODELS_DIR` 非空即**唯一权威**（`pipeline/asr/inference.py` 与 `pipeline/subtitle_to_audio.py` 同规则）；为空才回退 `<repo_root>/models`（dev 保持现状）。env 指向不存在/不含所需子目录时 **FAIL 并报路径**，不得回退到 `<repo_root>/models`；两处目录并存时以 env 为准，preflight 打一条日志（INFO：`models dir=<env值> (STUDYHACK_MODELS_DIR 覆盖 repo 默认 <repo_root>/models)`）。
   - 注入链固定：`sidecar.ts` →（`STUDYHACK_RUNTIME_ROOT` + `STUDYHACK_MODELS_DIR` 环境变量）→ `server/api/deps.py` → `RunnerSettings(runtime_root, models_dir)` → `server/runner/context.py` → 阶段子进程（`ProcessManager.run(env_extra=...)` 继承现有 `os.environ`）。
   - `STUDYHACK_MODELS_DIR` 默认值由 sidecar 计算为 `<data_directory>/models`；不得在服务端自行猜数据目录。
3. **启动前硬失败（替代“仅告警”）**：worker 取到任务、构造 argv / 调 `ProcessManager.run` **之前**跑 `preflight()`；有问题 → 用现有 `_fail(ctx, code, message)` 落 `failed` + `error={code:"environment_not_installed", message:<中文>}` 并 `store.emit`（事件可见），**不 Popen、不写产物**、percent 不进 RUNNING；修好后 `retry` 正常。
   - `/api/voices` 等只读接口不因 preflight 失败而拒服务：app 启动仍只记日志，但级别升 ERROR 并输出中文摘要 + 三个解释器的 `source(runtime|dev|missing)` 与 `models_dir`。**〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**本条在"无 `runtime\server`"场景下的含义已变更：sidecar 由内置 Python 拉起、app 能正常起服务，preflight 缺的是 asr/tts 推理环境；任务仍须在入队执行前硬失败（`environment_not_installed` + 中文指引），**不得**因为服务可起就把缺 asr/tts 降级为 WARNING 放行到 Popen。
4. **兼容性**：开发者源码树（无 `STUDYHACK_RUNTIME_ROOT`、无 `STUDYHACK_MODELS_DIR`、有双 `server/*/.venv`）行为与现状等价（走 dev 回退与 `<repo_root>/models`）。
5. **冻结项**：`STUDYHACK_JOBS_ROOT`/`STUDYHACK_VOICES_ROOT`/`STUDYHACK_DESKTOP_TOKEN`/`HF_ENDPOINT`/ready-file/令牌握手不变；`runner.py` 现有阶段链、串行单子进程、取消/artifacts 语义不变；`runtime_bootstrap` 的下载落点与 venv 创建逻辑不改。

## 涉及文件（写边界，超出即违规）

1. `server/runner/context.py`：新增 `RUNTIME_ROOT_ENV`/`MODELS_DIR_ENV`、`default_runtime_root()`、`venv_python(..., runtime_root)` 的 runtime→dev 解析与 `source` 标记；`RunnerSettings` 增 `runtime_root`/`models_dir`，`default()` 按契约 1/2 填值；`media_python` 取 asr 结果。
2. `server/runner/runner.py`：`preflight()` 增中文缺项（含 source 与 models_dir 及缺失子目录 `Qwen3-ASR-1.7B-hf`/`Qwen3-ForcedAligner-0.6B-hf`/`Fun-CosyVoice3-0.5B-2512`）；`_execute` 前硬失败分支；启动时一条 models 优先级日志。
3. `server/api/deps.py`：读 `STUDYHACK_RUNTIME_ROOT`/`STUDYHACK_MODELS_DIR`，无论是否 dev override 都用 `RunnerSettings.default()` 后覆盖 `runtime_root`/`models_dir`（`jobs_root` 沿用 `STUDYHACK_JOBS_ROOT`）。
4. `server/app.py`：仅把 preflight 日志升级为 ERROR + 中文摘要（不改停止/启动顺序、不改 lifespan 结构）。
5. `web/desktop/src/sidecar.ts`：环境对象增 `STUDYHACK_RUNTIME_ROOT`（`<appDataDirectory>/runtime`，若外部已设则尊重）与 `STUDYHACK_MODELS_DIR`（`<dataDirectory>/models`）；其余变量与命令参数不变。
6. `pipeline/asr/inference.py`：`MODELS_DIR` 改为读 `STUDYHACK_MODELS_DIR`，否则 `PROJECT_ROOT/"models"`；`ASR_MODEL_DIR`/`ALIGNER_MODEL_DIR` 名称不变。
7. `pipeline/subtitle_to_audio.py`：`--model-dir` 默认值改用同一 env 规则（`os.environ` → 否则 `ROOT/models/...`）；不改其它参数与流程。
8. **允许新增测试**（归 verify 落 `tests/`，本卡不写）：`tests/server/test_t036_runtime_wiring.py`、`tests/web/verify_t036_install_preflight.ps1`。

## 实现要点

1. `context.py`：`default_runtime_root()` 与 `runtime_bootstrap.default_runtime_root()` 语义一致（优先复用导入；若该模块导入有重副作用则写等价实现，并由测试交叉断言两者同值）。`venv_python` 返回 `(path, source)` 或设置 `RunnerSettings.*_source`，供 preflight 与日志引用；**不改变** `python_for()` 的三键映射。
2. `runner.py`：把“路径存在 + 模型子目录存在”收敛为 `preflight()` 的纯检查（不启动子进程、不读模型、不联网），便于 pytest 直接调用；`_execute` 中 `ctx.video is None` 判断之前调用，失败信息形如 `环境未安装，请运行环境自检：asr 解释器缺失 <runtime_path>；可回退 <dev_path>；模型目录缺少 <subdir>`。
3. `deps.py`：当前“无 override 就走全局默认 Runner”的短路会绕开 env；改为始终按 env 构造 settings（无 override、无 jobs env 时等于 `RunnerSettings.default()`，结果不变），保持 `key` 比较逻辑不重复建 Runner。
4. `inference.py`/`subtitle_to_audio.py`：env 只在模块装载/argparse 默认处求值，阶段子进程继承即生效；**禁止**在函数内做“找不到 env 就换目录”的二次猜测。
5. 中文错误文案固定含关键词“环境未安装，请运行环境自检”，便于 T-034 与 verify 断言；错误 code 固定 `environment_not_installed`。

## 验收（verify 落地；未执行不得计 PASS）

1. **pytest 级**：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t036_runtime_wiring.py`
   - 断言：fake runtime（临时目录内 `asr/Scripts/python.exe`、`tts/Scripts/python.exe` 空文件）时 asr/tts 均解析到 runtime 且 `source=runtime`；仅 dev venv 存在且 runtime 缺 → `source=dev`，路径为 `server/*/.venv`；两者皆缺 → `preflight()` 非空且含“环境未安装，请运行环境自检”与两个候选路径；`STUDYHACK_RUNTIME_ROOT` 未设时按 `APPDATA` 推导（`monkeypatch` APPDATA）；**不出现**回退内置 python/系统 python 的分支（断言返回值与预期路径完全相等）。**〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**增补断言：`runtime\server` 存在与否**不影响** asr/tts 解析结果（构造 `runtime/server/` 但无 `asr`/`tts` → 仍 `missing` 且 preflight 非空，证明未把 server venv 或内置 Python 当回退）。
   - 断言：`STUDYHACK_MODELS_DIR` 设值 → `inference.MODELS_DIR` 与 `subtitle_to_audio` 默认 model-dir 均等于该值；未设 → `<repo_root>/models`；设成不存在目录 → preflight 报缺、不静默改用 `repo/models`；两目录并存时 preflight 日志含“覆盖”字样。
   - 断言：worker 在 preflight 失败时不调 `ProcessManager.run`（monkeypatch 断言零调用）、job 落 `failed`、`error.code=environment_not_installed`、事件流可见、percent 未进 RUNNING；修好后 `retry` 可再次入队。
2. **安装态集成（不装包、不跑模型）**：`powershell -NoProfile -File tests/web/verify_t036_install_preflight.ps1`
   - 构造 `win-unpacked` 形态：`resources/{server,pipeline,web/dist}` + 临时 `runtime_root`，用目录 junction（`cmd /c mklink /J`）把 `runtime\asr`→现有 `server/asr/.venv`、`runtime\tts`→`server/tts/.venv`；临时数据目录建 `models/{Qwen3-ASR-1.7B-hf,Qwen3-ForcedAligner-0.6B-hf,Fun-CosyVoice3-0.5B-2512}` 空目录。
   - 断言：设 `STUDYHACK_RUNTIME_ROOT`/`STUDYHACK_MODELS_DIR` 后 `Runner.preflight()` 为空；解析结果 `source=runtime`（非 dev）；删掉一个 junction → preflight 非空且文案含“环境未安装”；全程零 pip 安装、零模型加载，`server/asr/.venv`、`server/tts/.venv` 文件哈希运行前后一致；junction 不可用（无权限/失败）时脚本必须报 BLOCKED 并记录实际错误，**不得**伪造通过或改复制 5G venv。**〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**新增断言（同脚本或并列一节）：**不建 `runtime\server`** 时用安装目录内置 Python 启动 sidecar 成功（ready 握手 + `/api/health` 200，解释器来源记为 builtin），此时 asr/tts 缺失仍由 `Runner.preflight()` 给 `environment_not_installed` 与中文指引"环境未安装，请运行环境自检"，任务不 Popen、零产物；再补建 `runtime\server`（可用 junction 指向临时 venv）后 sidecar 改走它，asr/tts 解析结论不变。
3. **打包体积**：`npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:build`
   - 断言：typecheck/build 无回归；记录 dist 与 installer 实际体积，确认相对 T-035 基线**未因本卡增长**（本卡无新增载荷），产物内**不含** `.venv`/模型。
4. **开发者模式冒烟（人工，Lead 执行）**：源码树无 env 覆盖启动，跑一个 30s 短视频任务，ASR→TTS→compress→render 全绿、日志显示 `source=dev` 与 `models=<repo_root>/models`。verify 报告标注“人工/未执行”。

## 禁止事项

- 禁止把 `.venv`/模型打进安装包或复制 venv 内容；禁止改 `server/{asr,tts}/.venv` 内任何文件、禁止 pip install 到被 junction 指向的 venv。
- 禁止缺环境时静默降级（回退内置 python、`runtime\server`、系统 python、`repo/models` 或另一模型目录）；禁止把 preflight 失败当 WARNING 放行到 Popen。**〔2026-11-30 T-036 增补·内置轻依赖；不重开原段落语义〕**括号内"回退内置 python、`runtime\server`"**仅约束 asr/tts/media 解释器**；sidecar 自身走 `runtime\server`→内置 Python 属 T-035 契约 7 的正路，不受本禁令约束，也不得由本卡改写。
- 禁止改 `runtime_bootstrap.py` 的下载落点/venv 创建/`server_python()` 语义；禁止改 T-028 令牌、ready-file、socket 端口与进程树清理；禁止同任务内并发多子进程。
- 禁止改阶段链顺序、`stages.py` 的 `<repo_root>` 绝对路径风格、artifacts/取消/retry 语义；禁止无同意触发模型下载。
- 禁止改写边界外文件（含 `tests/` 落盘由 verify 负责、`web/src/`、`docs/` 其它章节）；禁止编造 junction 成功或人工冒烟结果。

## 开放问题

1. **junction/复制用于集成验证的可行性**：`mklink /J` 一般认为免管理员，但需实测 junction 路径下 venv 的 `pyvenv.cfg` 仍可被定位（`sys.executable` 走 junction 时 `sys.prefix` 可能落在真实路径）。若 junction 不可行，允许退回“仅解析层断言 + 真实安装态人工验证”，**不得**复制 5G venv 或改 venv；结论写入本卡证据。
2. **media 阶段是否需要 python**：`stage3_compress.py`/`stage4_render.py` 由 python 解释器执行、ffmpeg 走子进程，故仍需 python（当前借 asr venv）。是否可降到 `runtime\server`（17M，含 pyyaml）以省依赖，属后续评估，本卡沿用 asr 解析结果，**不新增 venv、不改阶段实现**。
3. **`STUDYHACK_MODELS_DIR` 与 HF 缓存的关系**：引导器直接写 `<data_dir>/models/<repo_name>`（`runtime_bootstrap.py:1276`），本卡只读不搬；若将来引入 HF cache 语义，需另立卡，禁止在本卡改下载落点。
