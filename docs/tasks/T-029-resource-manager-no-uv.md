# T-029 无 uv ResourceManager 与用户数据分层

> 本轮 Lead 批准。状态：TODO；T-028 验收后实现双轨资源管理，verify 通过后才允许默认迁移。

- **ID**：T-029
- **标题**：无 uv ResourceManager、用户数据分层与按工作流下载
- **负责 agent**：backend（实现归 `server/`）；pipeline 仅做必要路径/配置适配；正式测试归 verify
- **改动边界**：backend 只写 `server/` 内 ResourceManager、manifest、下载器、硬件探测、runtime 安装、打包载荷与启动迁移；pipeline 仅允许必要路径/配置，不改算法。禁止写 `web/`、`tests/`、根文件、系统目录或现有 venv 内容。
- **依赖**：T-028 已通过 verify，沿用其随机端口/令牌、sidecar 清理和可选数据目录。T-029 双轨实现 → verify 无 uv 干净环境验收 → 默认启动/安装迁移 → 迁移后回归；跑模型/安装 smoke 串行。
- **输入（4 项）**：`docs/SPEC.md` §7；`docs/DESIGN.md` §11.2；`server/setup_and_start.bat`；`server/setup_and_start.py`。
- **状态**：TODO

## 冻结契约

1. 应用安装目录只读：应用代码、Electron、内嵌 Python 分发包、固定 requirements 与 wheelhouse 作为安装载荷；运行时不得向安装目录写 venv、缓存、日志、模型或任务。
2. 用户数据目录在 T-028 选定根目录下分层：`runtime/`（base Python、`venvs/asr`、`venvs/tts`、`ffmpeg`）、`models/`（ASR/Aligner/TTS）、`jobs/`、`voices/`、`cache/downloads/`、`logs/`。空间预检、锁、临时文件和原子切换均在该根目录内。
3. 使用内嵌 Python 3.12 + venv/pip 从固定 requirements/wheelhouse 创建 ASR/TTS 独立环境；新路径不得调用 uv。先支持 NVIDIA 8GB/CUDA，依据显卡、驱动与 CUDA 兼容性选择固定 CUDA wheel；不支持时明确失败，不静默降级 CPU。
4. manifest 至少含 `schema_version/revision/platform/files`；每个文件记录相对路径、大小、SHA-256 与用途。安装/升级按 revision 校验后原子激活，不原地改写活跃 runtime。
5. 下载支持有序镜像、HTTP Range、`.part` 临时文件与重启续传；完成前校验声明大小和 SHA-256。校验失败、revision 不匹配或磁盘不足均受控失败，失败文件不得标记就绪。
6. 首次启动只初始化 runtime/FFmpeg 等公共依赖；ASR/Aligner 与 TTS 模型按工作流阶段按需下载、校验并解锁，不一次性下载全部模型，不并行加载 GPU 模型。Ollama 保持外部，只检查端点/模型并传 `keep_alive=0`。
7. 实现阶段保留 `server/setup_and_start.bat`、uv lock/缓存及现有 `server/asr/.venv`、`server/tts/.venv`，不得删除或改写。只有新路径在无 uv 干净 Windows 环境通过 verify，才允许切换默认启动/安装；旧文件/venv 的物理清理不在本卡授权范围。
8. ASR/TTS 串行、8GB 显存卸载、API 不载模型、jobs/voices 永久保留、取消进程树清理和现有任务/产物契约不变。YouDub-Desktop 仅借鉴分层，不复制代码或视觉。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/.venv/Scripts/python.exe -m pytest -q tests/server/test_resource_manager.py tests/server/test_runtime_manifest.py tests/server/test_runtime_download.py tests/server/test_runtime_hardware.py`。
   - 断言：数据分层完整；安装目录只读；内嵌 Python/venv/pip 使用固定 requirements/wheelhouse且无 uv 调用；NVIDIA 8GB/CUDA 选轮正确，不支持硬件明确失败；manifest revision/路径/大小/SHA-256 校验；镜像故障转移、Range/`.part` 续传、损坏/短缺文件拒绝与原子激活通过。
2. 命令：`server/.venv/Scripts/python.exe -m pytest -q tests/server/test_setup_environment.py tests/server/test_setup_media_check.py tests/server/test_setup_start.py tests/server/test_runner_cancel_windows.py`。
   - 断言：旧 uv 启动路径和现有 venv 在 T-029 实现阶段保持可用且内容未被改写；既有环境检查、媒体检查、单 worker 启动和 Windows 进程树取消无回归。
3. 命令：`powershell -NoProfile -File tests/server/verify_t029_clean_windows.ps1`。
   - 断言：在无 uv PATH 的干净 Windows 用户环境以非管理员安装；安装目录只读，默认/自定义数据目录可写；首次启动生成 base runtime/双 venv/FFmpeg；按工作流下载模型；中断后续传并校验 SHA-256；不支持 CUDA/校验失败/磁盘不足可见；退出无孤儿进程。
4. 命令：`powershell -NoProfile -File tests/server/verify_t029_real_smoke.ps1`。
   - 断言：打包应用使用 T-029 新 data runtime 和真实新模型完成 smoke30 全链；Ollama 外部且 `keep_alive=0`；ASR/TTS 串行、8GB GPU 用后卸载；jobs/voices 指向用户数据目录，产物可预览下载；记录 manifest revision、模型下载阶段、硬件/选轮和清理证据。
5. 命令：`powershell -NoProfile -File tests/server/verify_t029_cutover.ps1 && server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：仅在上一步新路径 verify PASS 后执行默认入口/安装切换；切换后无 uv 安装再次启动并通过健康检查/真实 smoke；旧 `setup_and_start.bat`、uv lock/缓存和现有 venv 文件仍保留且未被删除；全量测试无失败，skip 不计通过。

## 禁止事项

- 禁止新路径调用 uv、静默 CPU 降级、向安装目录/系统目录写入、未校验激活或一次性并行下载/加载全部 GPU 模型。
- 禁止删除或改写旧 uv 启动文件、lock/缓存、现有 `server/asr/.venv`、`server/tts/.venv`；默认迁移必须先过 verify。
- 禁止改 pipeline 算法、Stage1/TTS/Compress/Render 契约、API 上传/SSE/Range 语义或 tasks/voices 永久保留规则。
- 禁止 backend 写 `tests/`；YouDub-Desktop 代码/视觉复制；收口证据齐全前不得标 DONE。
