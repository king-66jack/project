# T-011 压缩时间轴 Render 烧录与媒体校验

- **ID**：T-011
- **标题**：压缩时间轴 Render 双语烧录/mux 与媒体校验
- **状态**：DONE（原 DONE 卡重开后再次完成，历史保留）
- **负责 agent**：pipeline
- **改动边界**：只写 `pipeline/` 内 Render 实现与 `pipeline/config.yaml:38-46` 烧录配置段；不得改 TTS、Stage1、VAD、Compress、其他配置段或 `tests/`。
- **依赖**：T-012；间接依赖 T-008、T-010，与其他 `pipeline/` 卡串行派发。
- **输入**：`docs/SPEC.md` §4、§6；`docs/DESIGN.md` §5、§6；`pipeline/config.yaml:38-46`；`docs/ISSUES.md` I-13/I-14。

## 重开历史

原 T-011 的 DONE 状态及既有验收历史保留。修订冻结 2026-11-28 经 Lead 批准重开为 TODO；以下压缩时间轴契约取代原静音补足和保源时长目标，不抹除历史。

## 目标

Render 仅按压缩图 mux 无声压缩片、最终 WAV 与 retimed 双语烧录字幕，直接烧录英上中下；不得重新压缩时间轴。删除 `apad` 静音补足，保留编码与抽帧质量契约。

## 验收项

1. 命令：`python -m pytest -q tests/pipeline/test_render_burnin.py`。
   - 断言：使用 subtitles 直接烧录，英文在上、中文在下；不存在以 `mov_text` 替代的实现；Render 仅烧录/mux，不修改压缩图时间轴。
2. 命令：`python -m pytest -q tests/pipeline/test_render_encoding.py`。
   - 断言：x264 CRF20/medium，保持源分辨率和源帧率；AAC 48kHz/192kbps；不使用 `apad` 静音补足或 `-shortest`，不截断音频。
3. 命令：`python -m pytest -q tests/pipeline/test_render_durations.py`。
   - 断言：最终 WAV、成片视频、成片音频、容器时长均等于压缩图终点，两两差≤1 输出帧；不再比较源时长，失败保留 WAV/SRT/压缩图审计产物。
4. 命令：`python -m pytest -q tests/pipeline/test_render_frames.py`。
   - 断言：对输出抽帧可见双语字幕，字幕与最终压缩时间轴的 retimed SRT 一致。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- 禁止 `apad`、`-shortest`、改变源分辨率/帧率、通过截断对齐时长或恢复“源↔成片≤1帧/保源时长”旧不变量。
- 禁止在 Render 做变速、裁切、补停顿或其他时间压缩；Compress 独占时间轴。
- 禁止修改 TTS 文本/自然音频、Stage1 语义或 `stage3_compress` 配置。
- 禁止顺带重写本卡边界之外的配置段。
