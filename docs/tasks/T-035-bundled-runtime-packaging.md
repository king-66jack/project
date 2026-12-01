# T-035 内置瘦运行时打包与首次引导安装

> 2026-12-01 Lead 定案（发布形态与体积已核实，直接采用）。状态：TODO；串行依赖 T-034 收口后开工；涉及装依赖/下模型的验证项与 T-034/T-033 链串行，跑模型的验证独占 GPU。
>
> **〔2026-12-02 收敛修订：本卡多处被后续卡取代，正文仅在下述行加标注，不改原段落语义〕**
> - 本卡契约 1 第 2/3 目、4、7、9 的“runtime 落 `%APPDATA%\studyHack\runtime`、卸载保留该目录”**被 T-039/T-040/T-042 取代**：runtime 与 models 并列固定 `<安装目录>\{runtime,models}`，`STUDYHACK_RUNTIME_ROOT` 仅开发态生效，卸载保留安装目录下两目录；本卡的 venv 三份/不合并、载荷清单、镜像与续传口径继续有效。
> - 本卡契约 10 与验收 4、禁止事项中的“`appId=com.studyhack.desktop`、`productName=studyHack`、`userData` 不变”**被 T-041 取代**：`appId=com.dubstudio.desktop`、`productName=DubStudio`、`userData=%APPDATA%\DubStudio`（旧 `%APPDATA%\studyHack` 不读取、不迁移、可手工删除）。
> - 本卡契约 1 第 2 目“默认数据目录 `~/studyHack`”**被 T-041 取代**：默认 `<home>\DubStudio`。详见 `docs/tasks/T-041-brand-appid.md` 与 DESIGN §11.3。

- **ID**：T-035
- **标题**：安装包内置瘦 Python + ffmpeg + 后端源码，首次引导安装推理依赖与 hf-mirror 模型
- **负责 agent**：frontend（`web/desktop/` 打包配置、解释器解析、NSIS 脚本、进程启动路径）+ backend（`server/` 运行时引导、磁盘预检、pip/模型下载执行器）；正式测试归 verify
- **改动边界**：frontend 只写 `web/desktop/electron-builder.yml`、`web/desktop/installer.nsh`、`web/desktop/src/main.ts`、`web/desktop/src/sidecar.ts`，必要时新增 `web/desktop/src/runtime.ts` 与 `web/desktop/package.json` 的打包脚本条目；backend 只写 `server/desktop.py`、`server/desktop_check.py`（替换 T-034 留的执行器占位实现）并新增 `server/runtime_bootstrap.py`。`pipeline/` 仅作为打包载荷进包，不改源码算法。不得改 `web/src/`、`web/desktop/setup/*` 的交互语义（归 T-034）、`server/api/`、`server/runner/`、`pipeline/` 源码、`tests/`、环境或 lock。
- **依赖**：T-028 DONE 基线（sidecar、令牌、ready 握手、进程树清理）；**T-034 串行前置**（三步向导、显式同意门、9 项自检、6 个新 IPC 通道）；T-029 的 manifest 与下载器口径**复用不重设计**（见开放问题 4）。
- **输入（4 项）**：`docs/DESIGN.md` §11.1/§11.2；`docs/tasks/T-034-first-run-setup-wizard.md`（通道/同意门/自检项）与 `docs/tasks/T-029-resource-manager-no-uv.md`（manifest/下载/分层语义）；`web/desktop/electron-builder.yml`、`web/desktop/src/main.ts`（:187-215）、`web/desktop/src/sidecar.ts`（:145-162）；`server/desktop.py` + `server/desktop_check.py`。
- **状态**：TODO

## 断点（现状证据，不推翻）

1. `web/desktop/electron-builder.yml:9-22`：`files` 只含 `desktop/build`、`dist`、`package.json`；**不含** `server/`、`pipeline/`、Python、ffmpeg —— 装完无法启动后端。
2. `web/desktop/src/main.ts:187-215`：强制 `STUDYHACK_PROJECT_ROOT`（绝对路径）+ `server/app.py` + `server/.venv/Scripts/python.exe` 同时可读可执行，否则以 `project_root_missing`/`project_root_invalid`/`project_environment_missing` 拦住进入。
3. `web/desktop/src/sidecar.ts:145-162`：写死 `path.join(projectRoot, 'server', '.venv', 'Scripts', 'python.exe')`，并把 `STUDYHACK_PROJECT_ROOT` 注入子进程。

结论：终端用户即使装好安装包，仍必须自备源码树与双 venv，等于"只下载 app 却跑不起来"。本卡消除该硬依赖。

## 冻结契约

1. **发布形态与布局（Lead 已定）**：内置瘦 Python 运行时 + 后端源码进安装包；推理依赖首次引导 pip 安装；模型走 hf-mirror 下载。
   - 安装目录**只读**：壳、前端 `dist`、`server/`、`pipeline/`（纯源码）、瘦 Python、ffmpeg/ffprobe。
   - `<数据目录>/models|jobs|voices`：用户数据与模型同根，数据目录可选盘，默认 `~/studyHack`〔2026-12-02 T-041 改默认 `~\DubStudio`，旧目录不自动接管〕。
   - `%APPDATA%\studyHack\runtime\`（固定 `userData`）〔2026-12-02 取代：安装态改 `<安装目录>\runtime`（T-039/T-040）；`userData` 目录名已改 `%APPDATA%\DubStudio`（T-041）〕：`runtime\server`（fastapi/uvicorn/python-multipart/pyyaml，由它启动 sidecar）、`runtime\asr`、`runtime\tts` **三个 venv**；`asr`/`tts` **不合并**（transformers pin 冲突），合并只作"日后评估"。**本条替代 T-029 把 `runtime/` 放数据目录的分层**；DESIGN §11.2 该差异已由 2026-11-30 T-035 增补段承接（原段落不改），本卡不重写 DESIGN 正文。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**服务端轻依赖（fastapi/uvicorn/python-multipart/pyyaml/pydantic/huggingface_hub）改由构建期预装进内置 Python 的 site-packages（见冻结契约 3）；`runtime\server` 由此降为**可选隔离环境**（③仍可建、可缺），缺它既不阻塞 sidecar 启动、也不使 `python_runtime` 自检 FAIL。`runtime\asr`/`runtime\tts` 的落点、"不合并"结论与首次安装语义全部不变。
   - 实测体积（写进卡，禁止再"估"）：模型 15G（`Qwen/Qwen3-ASR-1.7B-hf` 3.9G、`Qwen/Qwen3-ForcedAligner-0.6B-hf` 1.8G、`FunAudioLLM/Fun-CosyVoice3-0.5B-2512` 9.1G）；`asr` venv 5.0G、`tts` venv 6.0G（torch 2.6.0+cu124 各 4.4G，两 venv pin 冲突不可合并）；server 依赖 17M（fastapi/uvicorn/python-multipart/pyyaml）；ffmpeg 8.0.1 essentials + ffprobe 190M；Python 3.12.14 x64（`pyproject` 要求 `>=3.12,<3.13`）。安装包目标 400-500MB；首次需 ≈26GB 磁盘。
2. **安装包载荷清单（按目录显式列出，禁止 `**/*` 全量吞）**：`web/dist`；`server/` 源码；`pipeline/` 纯源码——三者必须写明排除项：`.venv`/`venvs`、`vendor` 之外的缓存、`__pycache__`/`*.pyc`、`.pytest_cache`、`tests/` 与测试夹具、`resource/jobs`、`work/` 产物、`*.log`；瘦 CPython 3.12；`ffmpeg/bin/ffmpeg.exe` + `ffprobe.exe` + license（剔除 essentials 包内文档，只留 binaries+license）。**不得**把模型或 venv 打进去。
3. **瘦 Python 产物（已定，Lead 默认值）**：选 **python-build-standalone 3.12.14 x64** 解压版——自带 `venv`/`pip`/`ensurepip` 且可重定位，零额外改造。~~(B) Windows embeddable + `get-pip`~~ **划掉**：默认缺 `venv`/`ensurepip`，须手工补 `venv` 并在 `python312._pth` 放开 `import site`，易被后续升级打回。
   仍须满足：能 `-m venv`、能 `-m pip install`、**不含 torch**、`sys.version_info[:2]==(3,12)`；实测体积与解压文件数记入本卡证据。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**构建期 `build-assets.mjs` 装配瘦 Python 后，用**该 Python 自身 pip**（清华索引 `https://pypi.tuna.tsinghua.edu.cn/simple`）把 fastapi、uvicorn、python-multipart、pyyaml、pydantic、huggingface_hub 装进其 `site-packages`；包体预计 **+20–30MB**（只记实测，不写估算值作结论）。仍**不含 torch**，不得预装 asr/tts 推理依赖，不得把模型装进 site-packages，也不得改动机器上已有 venv。
4. **运行时引导与 T-034 分工（不得互相侵入）**：壳用**内置 python** 跑 T-034 的 9 项自检（`python_runtime`/`ffmpeg`/`ffprobe`/`gpu`/`vram`/`model_asr`/`model_tts`/`ollama`/`disk`）；缺依赖或模型时进向导；**用户显式同意**（T-034 的 `studyhack:setup:consent` + `plan_id`）后，才由内置 python 建 `<安装目录>\runtime\{server,asr,tts}` 三个 venv 并装依赖（2026-12-02 T-039/T-040 取代原 `%APPDATA%\studyHack\runtime`）。T-034 只管 UI 与拦截流，执行器与全部副作用在本卡。
   - **为何三个 venv（已定）**：ASR/Aligner 侧与 TTS 侧 transformers（4.51 vs 5.22）pin 冲突，合并会破坏一侧，本卡**不合并**；合并可行性只作"日后评估"（开放问题 5），不在本卡实施。
   - **server 依赖落点（已定）**：`runtime\server` 独立 venv，装 fastapi/uvicorn/python-multipart/pyyaml（17M），由它的 python 跑 `server/app.py`（sidecar）；`-m desktop_check` 仍走内置 python（只读、无 server 依赖）。不再把 server 依赖塞进 `runtime\asr`，也不得静默自建第四个 venv。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**`runtime\server` 由"必需"改判"**可选隔离**"：内置 Python 已自带同组轻依赖、可独立跑 `server/app.py`；③自检通过后仍允许按此条建 `runtime\server` 作隔离/升级测试环境，两处并存时按契约 7 顺序优先 `runtime\server`。不得据此在 `runtime\asr`/内置 Python 里重复装 torch，也不得新增第四个 venv。
5. **pip 源（已定）**：普通 pypi 包用**清华镜像**（`https://pypi.tuna.tsinghua.edu.cn/simple`），最终命令写入计划并对用户可见。**torch cu124**：优先国内 pytorch wheel 镜像；实现时必须**先探测可达**（探测命令与结果记入本卡证据），不可达才回退官方 `https://download.pytorch.org/whl/cu124`（作附加索引，不替换主索引）。**禁止写死未验证 URL**，禁止假定任一镜像可用。
6. **模型来源**：`HF_ENDPOINT=https://hf-mirror.com`，模型落 `<数据目录>/models/`；清单固定三仓库 + 音色提示 `voice_odette/prompt.wav`（源在 `server/tts/voice_odette/`，随包或首装复制到 `<数据目录>/voices/`）。**禁令：不得把非镜像官方直连（huggingface.co）写死为默认源**；不得编造 SHA-256——哈希一律在下载完成后**本地计算**并写入 manifest（结构对齐 T-029 `files[].sha256`），来源清单待 T-029 manifest 就绪后交叉校验（见开放问题 3）。
7. **sidecar 解释器解析顺序（`sidecar.ts` 单点实现，`main.ts` 只读结果）**：
   1. `<安装目录>\runtime\server\Scripts\python.exe`（原 `%APPDATA%\studyHack\runtime`，2026-12-02 T-039 改）存在且 `fastapi`/`uvicorn`/`python-multipart`/`pyyaml` 可导入 → 用它启动 `server/app.py`；
   2. ~~否则回落到**安装目录内置 python** 作解释器，但**立即**以"环境未安装"（`runtime_not_installed`）明确失败并引导回向导第 ③ 步，**不得静默跑**（内置 python 无 server 依赖，硬跑只会得到难懂的 ImportError）；~~
      **〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕第 2 顺位改判**：`runtime\server` 不存在时**直接用安装目录内置 python** 启动 `server/app.py`——其 site-packages 已预装 fastapi/uvicorn/python-multipart/pyyaml/pydantic/huggingface_hub（契约 3），可正常 import。**不再**因"无 runtime"报 `runtime_not_installed`、不拦截进向导、不算环境未装；启动失败按通用 sidecar 启动错误上报（中文摘要 + 日志路径），不得静默吞错、不得自动去装依赖。**本序只管 sidecar**；asr/tts（含 media）解释器仍按 T-036 契约 1 解析，缺则 preflight 硬失败，环境在 ③ 装。
   3. 开发者覆盖：`STUDYHACK_PROJECT_ROOT` 或 `STUDYHACK_PYTHON` 显式设置时优先于以上，语义保留（文档标注"仅开发"）。
   环境注入保持 `STUDYHACK_JOBS_ROOT`/`STUDYHACK_VOICES_ROOT`/`STUDYHACK_DESKTOP_TOKEN` 不变，另加 `HF_ENDPOINT`；`PYTHONDONTWRITEBYTECODE=1`、`PYTHONNOUSERSITE=1` 保持。
8. **磁盘预检**：`<数据目录>` 与 `%APPDATA%` **可能分盘，各自独立检查**，不得只查一处；合计 ≈26GB（环境 ≈11G = `runtime\server` 17M + `runtime\asr` ≈5.0G + `runtime\tts` ≈6.0G，模型 ≈15G），超限即 FAIL 并给"换数据目录/清理"两条恢复路径；提示**分阶段**（先环境后模型），模型**逐工作流下载**（ASR/Aligner 与 TTS 分别解锁），不一次性拉 15G（呼应 DESIGN §11.2）。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**`runtime\server` 改为可选后，环境体积按"建则不建"两档计：不建时 ≈11G − 17M（可忽略，预检数值不变），建时按原 17M；双盘各自检查、分阶段提示与 FAIL 语义一律不变。
9. **NSIS 与卸载**：卸载**默认保留**数据目录与 `<安装目录>\runtime`、`<安装目录>\models`（2026-12-02 T-039/T-042 取代原 `%APPDATA%\studyHack\runtime`），仅当用户显式勾选（默认不勾）才删除；`deleteAppDataOnUninstall` 保持 `false`；`perMachine:false`、`allowElevation:false`、安装目录只读不变。
10. **冻结项**〔2026-12-02 T-041 取代其中三项：`appId=com.dubstudio.desktop`、`productName=DubStudio`、`userData=%APPDATA%\DubStudio`；其余继续有效〕：`appId=com.studyhack.desktop`、`productName=studyHack`、`userData`、bridge `window.studyHackDesktop`、既有 8 个 `studyhack:setup:*` 通道与 T-034 新增 6 个通道的名称/payload 全部不变；新增通道命名与 T-034 一致，不得另起前缀；可见显示名 `DubStudio`。

## 验收项（verify 在 `tests/` 落地）

1. **干净环境模拟**：`powershell -NoProfile -File tests/web/verify_t035_clean_boot.ps1`（本机模拟即可，不必新机）。
   - 断言：临时清空 `STUDYHACK_PROJECT_ROOT`、把 ffmpeg 从 `PATH` 隐藏（改名 `ffmpeg.exe.off`）后启动打包产物：壳**能进入**、不出现 `project_root_missing`；`ffmpeg`/`python_runtime` 由**安装目录**判定；缺 runtime 时给 `runtime_not_installed` 并停在第 ③ 步；`server/.venv` 不存在也不影响进入；恢复 `STUDYHACK_PROJECT_ROOT` 后回到覆盖路径。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**其中"缺 runtime 时给 `runtime_not_installed` 并停在第 ③ 步"**撤销**：干净机①`python_runtime` **直接 PASS**（内置 Python 已含轻依赖），无 `runtime\server` 也能进壳并拉起 sidecar；仅当 asr/tts 解释器缺失时才由 T-036 preflight 落 `environment_not_installed` 并给中文指引。断言改为：无 `runtime\server` 时壳进入、`python_runtime=PASS`、sidecar ready 握手成功、`/api/health` 可读。
2. **内置 python 自检**：`"<install>\python\python.exe" -m desktop_check --json`。
   - 断言：输出 `schema_version`/`generated_at`/`ok` 且 T-034 定义的 **9 个 `id` 全在**，`status` 仅取 `PASS|WARN|FAIL|UNKNOWN`；不复用 `server/asr/.venv`；只读（运行前后数据目录与安装目录文件哈希不变）；`sys.version_info[:2]==(3,12)`。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**新增断言：`"<install>\python\python.exe" -c "import fastapi, uvicorn, yaml, multipart, pydantic, huggingface_hub"` 退出码 0（`python-multipart` 的导入名为 `multipart`、`pyyaml` 为 `yaml`，以实际安装名为准）；该断言不得联网、不得临时 pip install，且在无 `runtime\server` 的干净目录下运行。
3. **执行器与同意门**：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_runtime_bootstrap.py`（dev 机 pytest 用现有 venv，被测执行器以 dry-run/注入失败模式覆盖）。
   - 断言：无 `accepted=true` 时 `install-start` 返回 `blocked` 且不产生文件/子进程；同意后返 `run_id` 并按 `studyhack:setup:progress` 的 `step_index/step_total/percent` 单调推进；注入 pip 失败与 HF 下载中断 → `phase=error` + 可重试，重试从 `.part`/已完成步骤续起不重头；pip 命令含清华索引；模型步骤环境含 `HF_ENDPOINT=https://hf-mirror.com`；磁盘不足在**开始前**判 FAIL 且不启动子进程；**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**sidecar 解释器改为"`runtime\server`（若存在且可导入）→ 内置 Python"，不再要求先有 `runtime\server`：③选择建 `runtime\server` 时仍须验证 sidecar 由该 venv 的 python 启动，未建时须验证由内置 python 启动且无 `runtime_not_installed` 报错；torch 索引探测命令与结果写入证据（仅不可达才回退官方 cu124 索引，不得出现未验证写死 URL）；manifest 的 `sha256` 为本地实算值，无占位/编造哈希。
4. **打包产物**：`npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:build`。
   - 断言：产物含 `server/`、`pipeline/`、内置 python、`ffmpeg/bin/{ffmpeg,ffprobe}.exe`；**不含** `.venv`/`venvs`/模型/`__pycache__`/`*.pyc`/`tests/`；`appId`/`productName`（T-041 后为 `com.dubstudio.desktop`/`DubStudio`）/bridge 名未变；记录 dist 与 setup 实际体积（目标 400-500MB，超限须说明原因）。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**体积口径改为"原 400-500MB **+ 内置 site-packages 轻依赖 20–30MB**"（合计约 420-530MB），须分列记录内置 Python 目录与其中 `site-packages` 的实测大小；超 +30MB 须说明实际装入了哪些包。
5. **只能人工在干净机验证（不得伪造为自动通过）**：①真机 `%APPDATA%` 与数据目录**分盘**时的双盘预检；②首次从零装 ≈11G 依赖 + 15G 模型的端到端耗时与断网重试；③NSIS 卸载"保留数据"勾选项真实行为；④8GB 显存机上 ASR→TTS 串行 smoke。verify 报告须逐项标 PASS/未执行，未执行不得计入通过。

## 禁止事项

- 禁止把 `STUDYHACK_PROJECT_ROOT`/`server/.venv` 当**产品默认**路径（只允许开发者覆盖）；禁止"找不到 runtime 就静默用内置 python 硬跑"。**〔2026-11-30 T-035 增补·内置轻依赖；不重开原段落语义〕**后一条**收窄**：sidecar 用内置 Python 启动已是契约 7 的正路，允许且必须记 INFO（解释器来源=runtime|builtin）；仍禁止把内置 Python 当 asr/tts/media 解释器、禁止吞掉其启动失败、禁止在启动时自动 pip 补装依赖。
- 禁止把模型、venv、`__pycache__`、测试夹具打进安装包；禁止用 `**/*` 无过滤地把 `server/`、`pipeline/` 塞包。
- 禁止改 `appId`/`productName`/`userData`/bridge/既有 8 通道/T-034 的 6 个新通道名与 payload；禁止另起通道前缀。**〔2026-12-02 T-041 修订：`appId`/`productName`/`userData` 三项按 T-041 改为 `com.dubstudio.desktop`/`DubStudio`/`%APPDATA%\DubStudio`；bridge 与通道禁令不变〕**
- 禁止把官方直连（huggingface.co）写死为模型默认源；禁止编造 SHA-256；禁止无同意就装依赖/下模型/后台预取。
- 禁止写安装目录、`PATH`、注册表或系统 Python；禁止合并三个 runtime venv（`server`/`asr`/`tts`）；禁止删除或改写现有 `server/asr/.venv`、`server/tts/.venv`、`setup_and_start.bat`、uv lock。
- 禁止改 `web/src/`、`web/desktop/setup/*` 交互、`server/api/`、`server/runner/`、`pipeline/` 源码、`tests/`、环境或 lock；收口证据（含第 5 条人工项如实标注）齐全前不得标 DONE。

## 开放问题（2026-11-30 按 Lead 默认值收敛）

1. **瘦 Python 产物（已定）**：python-build-standalone 3.12.14 x64 解压版，保留 `pip`/`venv`；embeddable + get-pip 方案划掉（见冻结契约 3）。体积与解压文件数只记实测。
2. **torch 索引源（已定）**：优先国内 pytorch wheel 镜像，实现时**先探测可达**并记录探测命令与结果；不可达回退官方 `https://download.pytorch.org/whl/cu124`（附加索引）；普通 pypi 包走清华镜像。禁止写死未验证 URL（见冻结契约 5）。
3. **模型 SHA-256 清单（已定）**：下载完成后**本机计算** SHA-256 并写入 manifest，结构对齐 T-029（`files[{path,size,sha256,purpose}]`）。不得编造或抄录上游哈希；来源清单（URL/镜像）待 T-029 manifest 就绪后交叉校验，校验前该清单标"待校验"。
4. **T-029 复用边界（已定）**：T-035 交付"**首次引导下载器 + 引导装环境**"（建 runtime venv、装依赖、装首装模型）；T-029 保持"**工作流按需下载**"。二者共用同一 manifest schema 与同一套下载器，**不得演变成两套下载器**。接口交界点：
   - `manifest schema`：`schema_version/revision/platform/files[{path,size,sha256,purpose}]` 同构、同一 revision 命名空间；T-035 只写 runtime 与首装模型条目，T-029 只写按工作流模型条目，字段不得各写各的。
   - `下载器`：镜像有序失败转移、HTTP Range、`.part` 续传、大小+SHA-256 校验、校验后原子激活，是同一模块（T-029 落地）；T-035 只调用，不复制。
   - `根目录`：T-029 的 `runtime/` 原本在数据目录，本卡改 `%APPDATA%\studyHack\runtime`（2026-12-02 再改为 `<安装目录>\runtime`，T-039）——以**参数化根目录**解决，不 fork 实现。
   - `环境安装`：venv 创建与 pip 安装归 T-035（`server/runtime_bootstrap.py`）；T-029 只消费已就绪的 venv，不重复安装、不改写。
   - `磁盘预检`：共用同一预检函数与错误码；T-035 查"环境 + 首装模型"，T-029 查"按工作流模型"，分盘各自检查（冻结契约 8）。
5. **运行时 venv 合并可行性（日后评估，本卡不实施）**：若将来找到 transformers 4.51 与 5.22 共存方案（分 site-packages、单 venv 双 site 目录等），可省 5-6G；本卡只记录，不尝试，也不得据此改动三个 venv 布局。
6. **server 依赖落点（已定）**：独立 `runtime\server` 第三 venv（冻结契约 4），不再随 `runtime\asr`；实现发现不足须退回 Lead 决定，不得静默新增第四个 venv。**〔2026-11-30 T-035 增补·内置轻依赖；Lead 定案，受理有落点〕**轻依赖预装进内置 Python 后，本项改为：**默认不建 `runtime\server`**（sidecar 用内置 Python），③允许按需建作可选隔离环境；"不得新增第四个 venv"与"不得把 asr/tts 依赖塞进内置 Python"仍生效。原"唯一解"表述作废，其余不动。
