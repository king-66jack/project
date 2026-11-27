# T-011 Render 双语烧录与媒体校验

- **ID**：T-011
- **标题**：Render 双语烧录与媒体校验
- **状态**：TODO
- **负责 agent**：pipeline
- **并行组**：G1，T-008 之后、T-004 之前
- **改动边界**：只写 `pipeline/` 内 Render 实现与 `pipeline/config.yaml:38-46` 烧录配置段；不得改 TTS/Stage1/VAD、其他配置段或 `tests/`。
- **依赖**：T-008；与其他 `pipeline/` 卡串行派发。
- **输入**：`docs/SPEC.md` §6（Render 质量红线）；`docs/DESIGN.md` §6（烧录契约）；`pipeline/config.yaml:38-46`；`docs/ISSUES.md` I-13。

## 目标

实现最终 Render 阶段，直接烧录英上中下双语字幕，落实编码、静音补足与输出媒体校验，并修正既有配置烧录段。

## 验收项

1. 命令：`python -m pytest -q tests/pipeline/test_render_burnin.py`。
   - 断言：使用 subtitles 直接烧录，英文在上、中文在下；不存在以 `mov_text` 替代的实现；`pipeline/config.yaml:38-46` 与烧录行为一致。
2. 命令：`python -m pytest -q tests/pipeline/test_render_encoding.py`。
   - 断言：x264 CRF20/medium，保持源分辨率和源帧率；AAC 48kHz/192kbps；音长不足静音补足，命令不使用 `-shortest`。
3. 命令：`python -m pytest -q tests/pipeline/test_render_durations.py`。
   - 断言：ffprobe 比较原视频、配音 WAV、输出成片三时长，两两差≤源视频 1 帧；失败保留 WAV/SRT 审计产物。
4. 命令：`python -m pytest -q tests/pipeline/test_render_frames.py`。
   - 断言：对输出抽帧可见双语字幕，且字幕与最终 retimed SRT 一致。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- 禁止 `mov_text`、`-shortest`、改变源分辨率/帧率或通过截断对齐时长。
- 禁止修改 TTS 文本/音频入槽策略和 Stage1 语义。
- 禁止 T-009 越权修改的 `pipeline/config.yaml:38-46` 之外配置段在本卡被顺带重写。
