# T-007 新 Runner 验收与真实回归

- **ID**：T-007
- **标题**：新 Runner 验收与真实回归
- **状态**：TODO
- **负责 agent**：verify
- **并行组**：G3，最终回归
- **改动边界**：只写 `tests/`；可执行服务、脚本与真实样片，不得修改 `pipeline/`、`server/`、`web/`、`docs/` 或根文件。
- **依赖**：T-003、T-005、T-006、T-009，且经主链间接包含 T-010、T-008、T-011、T-004。
- **输入**：`docs/SPEC.md` §6（质量红线）；`docs/DESIGN.md` §6（Render）、§9（失败）、§10（测试）。

## 目标

汇总各卡验收测试，通过新 Runner 对真实样片完成端到端 smoke，证明任务、媒体质量、取消和安装启动契约可复现。

## 验收项

1. 命令：`python -m pytest -q`。
   - 断言：ASR 既有回归及新增 Stage0/1、TTS、模型生命周期、Runner、API、Render、前端测试全部通过。
2. 命令：`python -m pytest -q tests/e2e/test_runner_real_smoke.py`。
   - 断言：由**新 Runner** 从真实输入生成全部产物；不得复用 `workspace/smoke30` 或其他旧手工产物；job/events 完整，终态成功，WAV 非静音。
3. 命令：`python -m pytest -q tests/e2e/test_render_media_contract.py`。
   - 断言：ffprobe 检查原视频、配音 WAV、输出成片三时长两两差≤源视频 1 帧；保持源分辨率/帧率，编码参数符合契约，抽帧可见英上中下字幕。
4. 命令：`python -m pytest -q tests/e2e/test_tts_quality_real.py`。
   - 断言：无截断/无上限 stretch/旧 SRT，真 B≤1.1，retimed SRT 与最终音频一致，最终峰值 0.7；超槽经 Stage1 缩短重合成，最终不可解时明确失败。
5. 命令：`python -m pytest -q tests/server/test_runner_cancel_windows.py`。
   - 断言：真实 Windows 进程树取消通过，无遗留推理进程；随后任务可继续执行。
6. 命令：`server\setup_and_start.bat`。
   - 断言：一行命令覆盖前端依赖安装与前后端启动，双 venv、TTS 锁、模型/Ollama 与 FFmpeg/FFprobe 检查结果明确。

## 禁止事项

- 禁止用 mock、静态 demo 或旧手工产物替代真实 smoke。
- 禁止为让测试通过而修改实现或放宽冻结阈值。
- 禁止删除审计产物，禁止把公网部署或音频克隆纳入回归。
