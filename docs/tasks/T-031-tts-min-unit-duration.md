# T-031 TTS 单元最短 0.8s

> 2026-11-30 Lead 批准。状态：TODO；依赖 T-030，串行交付。

- **ID**：T-031
- **标题**：TTS 单元最短 0.8s（复用字幕门配置键）
- **负责 agent**：pipeline（实现）；正式测试归 verify
- **改动边界**：只改 `pipeline/subtitle_to_audio.py` 单文件内的单元后处理与 manifest 记录；只读 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate.min_duration_seconds`。不得改 `pipeline/config.yaml`、`pipeline/stage3_compress.py`、`pipeline/asr/`、`server/`、`web/`、`tests/`、环境或 lock。
- **依赖**：T-030（先于本卡）；T-025 DONE 基线（字幕门与 799/800ms 边界）；T-008/T-026 自然 TTS、manifest/VAD、峰值与拼接基线。
- **输入（4 项）**：`docs/SPEC.md` §6（T-031 增补）；`docs/DESIGN.md` §5.10 职责句 + §5.13；`pipeline/subtitle_to_audio.py`（单元合成、`_pause_audio`/`_splice_settings`、manifest 记录段 `natural_duration`/`natural_samples`）；`pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`。
- **状态**：TODO

## 冻结契约

1. 单元自然音频下限**复用** `stage3_compress.subtitle_gate.min_duration_seconds`（当前 `0.8`）作为唯一来源；禁止新增 `stage2_dub.min_unit_duration_seconds`、代码内 0.8 常量或第二份配置。缺键、类型错误、非有限、≤0 时在加载模型前受控失败（`ValueError`），不回退硬编码。
2. 仅当某完整语义单元补足前 `clip` 时长 `< 下限` 时，在该单元 clip **尾部**追加低电平/短淡入淡出静音至下限；电平与淡化沿用既有安全拼接的低电平底噪口径（参照 T-022 5–10ms 交叉淡化），不得使用硬零。
3. 补足计入该单元 `natural_duration`、`natural_samples`（`natural_samples`/采样数与 WAV 完全一致）及 manifest 自然起止；后续停顿、峰值归一（0.7）、安全拼接与全片时间轴基于补足后音频。
4. ≥下限的单元不补足、不改变时长；补足只加尾部静音，不改 `text_zh/text_en`，不拉伸/压缩、不截断、不拆/并单元。
5. T-025 门及其 `799ms` 失败/`800ms` 通过边界、`42/20/2` 阈值、`stage3_compress.py` 与 `tests/` 既有门测试全部不碰。
6. 不变量：两层停顿 clamp、T-022 安全拼接、T-026 峰值 0.95/1/0.7、manifest/VAD/`vad_intervals.json`、英文汇集、Stage1 唯一改写 owner、8GB GPU 串行与 VAD/TTS 显式卸载均不变。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_tts_min_unit_duration.py`。
   - 断言：单元自然时长 `<0.8s` 补至 `>=0.8s`；`>=0.8s` 单元时长不变；补足段位于尾部且为低电平/淡化（无连续硬零、无静音段前后突跳）；`natural_duration` 与 `natural_samples` 均含补足量且与 WAV 采样一致。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_tts_min_unit_duration.py -k "config or key or fail"`。
   - 断言：下限读取 `stage3_compress.subtitle_gate.min_duration_seconds`；不存在 `stage2_dub.min_unit_duration_seconds`；缺键/非法值受控失败不回退；断言代码内无第二份 0.8 常量。
3. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_subtitle_density_gate.py tests/pipeline/test_tts_peak_retry.py`。
   - 断言：T-025 门 42/43、20/21、2/3 行、800/799ms 边界与 T-026 峰值策略全部无回归；manifest 字段结构不变。
4. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：全量无失败（skip 不计通过）；TTS/Compress/Render 与既有字幕门回归通过。

## 禁止事项

- 禁止新增第二份 0.8 配置/常量，禁止改写 `stage3_compress.subtitle_gate` 或 `stage3_compress.py`。
- 禁止硬零静音、时间拉伸/压缩、截断、改文本、拆/并单元或借压缩/Render 兜底。
- 禁止碰 T-025 门与既有 799/800ms 测试、改 `tests/`、环境或 lock。
- 禁止收口证据齐全前标 DONE。
