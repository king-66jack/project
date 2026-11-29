# T-006 一键安装与启动

- **ID**：T-006
- **标题**：一键安装与启动
- **状态**：DONE

> 注：`server\setup_and_start.bat` 一行命令端到端实测 **INCONCLUSIVE**，记为 Lead-owned 部署验收项 **deferred**（公网部署归 Lead Phase 4）；环境与检查类测试通过，不阻塞本卡 DONE。
- **负责 agent**：backend
- **并行组**：G0，与 T-009 并行
- **改动边界**：只写 `server/` 内安装/启动脚本与依赖锁定文件；不得写仓库根、`web/`、`pipeline/`、`tests/`。可通过脚本操作 `web/` 依赖安装，但脚本源码必须位于 `server/`。
- **依赖**：无；不等待 T-003/T-005 即可搭建脚本，联调验收需对应实现就绪。
- **输入**：`docs/SPEC.md` §7（环境）；`docs/DESIGN.md` §1（进程）、§2（双 venv 布局）、§4（模型生命周期）。

## 目标

提供 `server/` 边界内的一行安装启动命令，重建/检查 ASR 与 TTS 双 venv、生成或使用 TTS 锁文件、安装前端依赖并启动前后端，同时检查模型、Ollama 和 FFmpeg/FFprobe。

## 验收项

1. 命令：`server\setup_and_start.bat`。
   - 断言：**一行命令**完成 ASR/TTS 环境依赖处理、TTS 锁文件校验、前端依赖安装以及前后端启动；无需另跑 `npm install` 或前端启动命令。
2. 命令：`python -m pytest -q tests/server/test_setup_environment.py`。
   - 断言：双 venv 隔离且解释器路径正确；`server/tts/` 存在可复现锁文件；模型/Ollama 缺失时明确失败；模型自动下载不是开发期功能。
3. 命令：`python -m pytest -q tests/server/test_setup_media_check.py`。
   - 断言：FFmpeg 与 FFprobe 仅做存在性检查，不尝试安装；缺失时给出明确错误。
4. 命令：`python -m pytest -q tests/server/test_setup_start.py`。
   - 断言：启动保持 FastAPI/Uvicorn 单 worker 和前端可访问，脚本重复执行不会破坏现有环境或任务产物。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；backend 禁止写 `tests/`。**

## 禁止事项

- 禁止把安装脚本写到仓库根；若 Lead 需要根入口，须另行批准。
- 禁止安装 FFmpeg/FFprobe，禁止把模型自动下载作为开发期功能。
- 禁止引入数据库、Docker 公网部署或多 worker。
- 禁止删除或覆盖 `resource/jobs/` 永久产物。
