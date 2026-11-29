# T-012 视频运动分析与时间压缩

> 修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。

- **ID**：T-012
- **标题**：视频运动分析与时间压缩
- **状态**：DONE
- **负责 agent**：pipeline
- **改动边界**：只新建/修改 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress` 配置段；不得写其他实现路径或 `tests/`。
- **依赖**：T-008；完成后由 T-011 接续，与其他 `pipeline/` 卡串行派发。
- **输入**：`docs/SPEC.md` §4、§6；`docs/DESIGN.md` §5、§6、§10；源视频与 Stage1 完整单元；T-008 的 `vad_intervals.json`、自然时长与单元 manifest。

## 目标

以自然配音为音频主轴，使用纯 CPU ffmpeg/opencv 以 5fps signalstats/帧差分析运动，生成连续压缩图及最终时间轴产物。Compress 独占时间轴，Render 仅烧录/mux。

## 输出契约

- 连续压缩图，逐段记录变速因子并给出压缩后时间轴终点。
- 无声压缩片、最终 WAV。
- 中文 SRT 与双语 SRT，均重定时到最终压缩时间轴。
- 零源自然间隙以冻结帧段承载：取末帧经 tpad clone 撑满间隙时长，画面保持上一帧，停顿由 T-008 音频间隙承担，映射连续。
- 显示级再切分：`split_cue_entry`/`_choose_cue_parts`/`_partition_detail` 在单元 span 内再切英中成对 sub-cue（配对计时 0.5EN+0.5ZH），单元 span、音频与压缩图终点不变；审计含 `count/unit_count/sub_cues_added/split_units/unit_spans_preserved/readability`，`checks.subtitles.count` 为字幕条数；极短单元仅折行，残余超限记入 `readability.over_limit_cues`。

## 时间段与默认阈值

- 纯空白（非语音+静态）：默认 8x 加速；仅空白≥30s 才裁切，裁后残留≤2s。
- 语音+静态画面：按配音时长自由变速；配音更长时允许视频减速<1x，以慢放保可读性。
- 语音+运动（鼠标/动画）：限速≤1.2x；非语音运动同样≤1.2x，保护鼠标轨迹上下文。
- 单元边界 0.3s 基线停顿由 T-008 写入主音频；本卡仅补运动限速超额静音，不叠加基线、不拉伸音频（`unit_pause_baseline_seconds` 仅记录在案）。
- 静态判定：YDIF<0.05 持续 3s。
- 上述数值均为 **Lead 批准默认值，可配置，实现时验证**。

## 验收项

1. 命令：`python -m pytest -q tests/pipeline/test_compression_map.py`。
   - 断言：压缩映射连续且每段变速因子可审计；纯空白默认 8x，仅≥30s 空白裁切且裁后残留≤2s；语音/非语音运动均≤1.2x；配音更长允许视频<1x；限速余量只补超额静音且不拉伸音频、不叠加 T-008 基线 0.3s。
2. 命令：`python -m pytest -q tests/pipeline/test_compression_media.py`。
   - 断言：输出无声压缩片、最终 WAV、最终时间轴中/双语 SRT 与连续压缩图；最终 WAV、无声压缩片终点与压缩图终点两两差≤1 输出帧，无 `apad` 静音补足。
3. 命令：`python -m pytest -q tests/pipeline/test_compression_media.py -k "cpu or cuda"`。
   - 断言：运动分析和压缩仅使用 CPU ffmpeg/opencv，不加载 GPU 模型，无 CUDA 调用，符合 8GB 环境。
4. 命令：`python -m pytest -q tests/pipeline/test_compression_map.py -k "config or static"`。
   - 断言：`stage3_compress` 配置段提供全部批准默认值；静态判定为 YDIF<0.05 持续 3s，5fps signalstats/帧差分析可审计。

**新增验收测试由 verify 写入 `tests/pipeline/test_compression_map.py`、`tests/pipeline/test_compression_media.py`；实现 agent 禁止写 `tests/`。**

## 禁止事项

- 禁止恢复 C/A/B 塞槽、超槽回退、`apad` 或保源时长旧不变量。
- 禁止对非极长空白裁切，禁止运动时间段超过 1.2x，禁止用音频拉伸吸收限速余量。
- 禁止加载 GPU 模型或调用 CUDA，禁止把压缩/变速职责转交 Render。
- 禁止修改 T-008/T-010/T-011 所属实现或测试。
