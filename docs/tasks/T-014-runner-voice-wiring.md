# T-014 Runner 零样本音色接线（--prompt-wav）

- **ID**：T-014
- **标题**：Runner 零样本音色接线：上传音色传 --prompt-wav，pipeline 零改动
- **状态**：DONE
- **负责 agent**：backend
- **改动边界**：只写 `server/`（`server/runner/stages.py` TTS command 段、`server/runner/context.py` voice 解析、`server/api/jobs.py` 创建校验）；不改 `pipeline/`、`web/`、`tests/`。
- **依赖**：T-013、T-015（两者完成后执行）。
- **输入**：`docs/DESIGN.md` §7.4（Runner 接线）、§7.1；`server/runner/stages.py`；`pipeline/subtitle_to_audio.py` CLI 段（只读，`--prompt-wav` 与 .lab 自读逻辑）。

## 目标

让用户上传音色真正用于生产 TTS：Runner 对 uploaded 音色传 `--prompt-wav resource/voices/{id}/prompt.wav`（`prompt.lab` 同目录，入口自读参考文本）；内置音色维持现有 `--voice` 路径。**`pipeline/` 零改动**（现有 CLI 已支持零样本，本卡只做接线）。

## 契约要点

- 创建任务时 `voice_id` 须为已知音色（内置或上传，以 T-013 合并目录为准），未知 400（既有冻结语义）。
- uploaded：TTS 子进程命令含 `--prompt-wav` 指向 `resource/voices/{id}/prompt.wav`；builtin：维持 `--voice`，默认 `voice_odette` 行为不变。
- 音色解析失败（目录/文件缺失）应明确任务错误落盘，不得静默回落默认音色伪装成功。
- 不改 TTS 唯一生产入口、阶段序、SSE payload、峰值/卸载契约。

## 验收项（测试由 verify 在 tests/ 补，依赖本卡完成）

1. 命令：`python -m pytest -q tests/server/test_runner_voice_wiring.py`。
   - 断言：uploaded 音色任务 TTS 命令含 `--prompt-wav resource/voices/{id}/prompt.wav`；builtin 任务维持 `--voice`；未知 voice_id 创建 400；音色文件缺失任务明确失败不回落。
2. 命令：`git diff --stat -- pipeline/`。
   - 断言：本卡实现期间 `pipeline/` 零 diff（零样本能力全部来自现有 CLI）。

## 收口证据（Lead 最终 PASS）

- `server/.venv/Scripts/python.exe -m unittest tests.server.test_voices_api tests.server.test_jobs_history tests.server.test_runner_voice_wiring`：指定三模块合计 **20 tests OK**，覆盖 uploaded 的 `--prompt-wav` 接线、builtin 的 `--voice`、未知音色 400 与缺失文件明确失败；本卡 `pipeline/` 零改动。
- 上传音色真实 zero-shot smoke **PASS**：Runner 使用上传参考音频完成真实链路，最终时长差 **0.007s**（≤0.04s），抽帧确认烧录字幕可见；未复用旧手工产物。
- 全量 pytest 的 30 个 API skip 已由上述 unittest 补齐，skip 不计通过；临时双环境口径保留，`uv` 移除仍 deferred。

## 禁止事项

- 禁止修改 `pipeline/` 任何文件（含 `subtitle_to_audio.py`、`config.yaml`）；禁止新增第二 TTS 入口。
- 禁止 API/Runner 主进程加载模型；禁止改动阶段序与冻结 payload。
- 禁止写 `web/`、`tests/`。