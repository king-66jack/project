# T-007 新 Runner 验收与真实回归

> 修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。

- **ID**：T-007
- **标题**：新 Runner 验收与真实回归
- **状态**：DONE
- **负责 agent**：verify
- **并行组**：G3，最终回归
- **改动边界**：只写 `tests/`；可执行服务、脚本与真实样片，不得修改 `pipeline/`、`server/`、`web/`、`docs/` 或根文件。
- **依赖**：T-003、T-005、T-006、T-009，且经主链间接包含 T-010、T-008、T-012、T-011、T-004。
- **输入**：`docs/SPEC.md` §4、§6；`docs/DESIGN.md` §5、§6、§9、§10；`docs/TASKS.md` 调度契约。

## 目标

汇总各卡验收测试，通过新 Runner 对真实样片和真实新管线完成端到端 smoke，证明任务、自然 TTS、压缩、媒体质量、取消和安装启动契约可复现。

## 验收项

1. 命令：`python -m pytest -q`。
   - 断言：ASR 既有回归及新增 Stage0/1、自然 TTS、Compress、模型生命周期、Runner、API、Render、前端测试全部通过。
2. 命令：`python -m pytest -q tests/e2e/test_runner_real_smoke.py`。
   - 断言：由**新 Runner** 从真实输入依次运行完整单元自然 TTS → compress → render 并生成全部产物；不得复用 `workspace/smoke30` 或其他旧手工产物；job/events 完整且含 compress 阶段，终态成功，WAV 非静音。
3. 命令：`python -m pytest -q tests/pipeline/test_compression_map.py tests/pipeline/test_compression_media.py`。
   - 断言：压缩映射连续；语音/非语音运动限速≤1.2x；仅≥30s 空白裁切且裁后残留≤2s；无 CUDA；限速余量仅在单元边界补停顿、不拉伸音频；批准默认值可配置。
4. 命令：`python -m pytest -q tests/e2e/test_render_media_contract.py`。
   - 断言：ffprobe 检查最终 WAV、成片视频、成片音频、容器与压缩图终点，两两差≤1 输出帧；不再比较源时长；保持源分辨率/帧率，编码参数符合契约，抽帧可见英上中下字幕。
5. 命令：`python -m pytest -q tests/e2e/test_tts_quality_real.py`。
   - 断言：完整单元自然合成，manifest 字段与英文汇集正确，`vad_intervals.json` 落盘；无截断、无 C/A/B 塞槽或超槽回退，最终峰值 0.7，最终 SRT 与压缩时间轴一致。
6. 命令：`python -m pytest -q tests/server/test_runner_cancel_windows.py`。
   - 断言：真实 Windows 进程树取消通过，无遗留推理进程；随后任务可继续执行。
7. 命令：`server\setup_and_start.bat`。
   - 断言：一行命令覆盖前端依赖安装与前后端启动，双 venv、TTS 锁、模型/Ollama 与 FFmpeg/FFprobe 检查结果明确。
   - 实测：INCONCLUSIVE，Lead-owned 部署验收 deferred（Phase 4，见 T-006），不阻塞本卡 DONE。

## 验收证据（Lead 批准收口记录）

- 全量 `python -m pytest -q`：**612 passed / 9 skipped**。
- 真实 smoke：新 Runner 真实新管线 job `20261128120801-edf8773f`，未复用旧手工产物。
- 时长不变量：最终 WAV/成片视频/成片音频/容器与压缩图终点实测三时长两两差 **0.009s ≤ 0.04s**（25fps 1 帧）。
- 模型生命周期：显存 **4905→44MiB**（用后卸载/清缓存）。
- SSE 终态 payload == GET；Windows 真实进程树取消 **PASS**；浏览器四类产物下载均 **200**。

## 禁止事项

- 禁止用 mock、静态 demo、旧手工产物或旧手工管线替代真实新管线 smoke。
- 禁止为让测试通过而修改实现或放宽冻结阈值。
- 禁止恢复源时长比较、C/A/B、超槽回退或 `apad` 作为通过条件。
- 禁止删除审计产物，禁止把公网部署或音频克隆纳入回归。
