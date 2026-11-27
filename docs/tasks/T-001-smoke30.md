# T-001 — 30 秒真实视频端到端 Smoke

- 状态：DONE
- 负责：Lead 调度；pipeline 执行；verify 核对
- 目标：验证目录迁移后的 ASR → 双语字幕 → 中文音频链路。
- 输入：从现有 CS168 Lecture 18 视频第 60 秒处剪切的 30 秒样例。
- 改动边界：仅 `workspace/smoke30/`、约定生成产物、本任务卡；不修改模型算法。
- 依赖：无。

## 验收项

1. `workspace/smoke30/input/smoke30.mp4` 时长约 30 秒。
2. ASR 与 Forced Aligner 成功产出 transcript/alignment。
3. 生成 `resource/subtitle/smoke30.en.srt` 与 `resource/subtitle/smoke30.srt`。
4. 双语 SRT 英文在上、中文在下，时间戳单调。
5. TTS 生成中文 WAV 与 retimed SRT。
6. 记录 ASR、Aligner、TTS 阶段显存释放情况。
7. 根目录测试保持通过。

## 禁止

- 重跑 1 小时 20 分钟完整视频。
- 修改事实层字段。
- 顺手修复无关问题。
- 将生成数据提交 Git。

## 证据

- 输入：`workspace/smoke30/input/smoke30.mp4`，FFprobe 时长 `30.000000s`，1280×720、25fps。
- ASR：识别英文，产出 68 个词；transcript 位于 `resource/transcript/smoke30/`。
- Forced Aligner：68/68 词精确对齐，`exact=68 fuzzy=0 fallback=0`；结果位于 `resource/alignment/smoke30/`。
- 英文字幕：`resource/subtitle/smoke30.en.srt`，8 cues。
- 双语字幕：`resource/subtitle/smoke30.srt`，英文在上、中文在下，时间戳单调。
- TTS：`resource/audio/smoke30_smart.wav`，时长 `28.393417s`；`mean_volume=-21.5dB`、`max_volume=-2.6dB`，非静音且未削波。
- 重定时字幕：`resource/subtitle/smoke30_smart.srt`，8 cues，最后一条结束于 `27.393s`，时间轴单调。
- 最终视频：`workspace/smoke30/output/smoke30_dubbed.mp4`，FFprobe 视频/音频/容器时长均为 `30.000000s`。
- 字幕合成画面：`workspace/smoke30/output/subtitle_check.png`，12 秒处可见英文上行、中文下行。
- 显存：ASR 使用 `cuda:0`、`bfloat16`；ASR 进程结束后才进入翻译/TTS；TTS 完成后 `nvidia-smi` 显示仅 `44 MiB`。
- 测试：根目录 `542 passed in 13.72s`。
- 运行警告：SDPA sliding-window 未实现、部分 PyTorch API 弃用、ONNX 部分节点回退 CPU；均未阻断本次 smoke。

### 已知限制

- Ollama 调用需临时设置 `NO_PROXY=localhost,127.0.0.1`，否则 httpx 0.28.1 会错误解析环境中的 `[::1]`。
- 30 秒样例英文原句被切到相邻 cue，第 6/7 条中文译文出现语义错位；链路通过，翻译切句质量未通过，已记入 `docs/ISSUES.md`。
- TTS 配音比原片短约 1.61 秒，最终视频以静音补齐到 30 秒。
