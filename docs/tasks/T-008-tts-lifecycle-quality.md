# T-008 完整单元自然 TTS 与 VAD/TTS 卸载

- **ID**：T-008
- **标题**：完整单元自然 TTS 合成（主音频）与 VAD/TTS 卸载
- **状态**：DONE（原 DONE 卡重开后再次完成，历史保留）
- **负责 agent**：pipeline
- **改动边界**：只写 `pipeline/subtitle_to_audio.py`、`pipeline/smart_dub.py`、`pipeline/asr/inference.py` 的 VAD 段及所属 TTS 辅助代码；不改 Stage1、Compress、Render、`pipeline/config.yaml` 或 `tests/`。
- **依赖**：T-010；完成后由 T-012 接续，与其他 `pipeline/` 卡串行派发。
- **输入**：`docs/SPEC.md` §4、§6；`docs/DESIGN.md` §4、§5；`docs/ISSUES.md` I-02/I-03/I-08/I-12；`pipeline/subtitle_to_audio.py` 与 `pipeline/asr/inference.py` VAD 段。

## 重开历史

原 T-008 的 DONE 状态及既有验收历史保留。修订冻结 2026-11-28 经 Lead 批准重开为 TODO；以下自然 TTS 契约取代原塞槽目标，不抹除历史。

## 目标

以 `subtitle_to_audio.py` 为唯一生产入口，按 Stage1 完整语义单元进行自然中文 TTS 合成，输出主音频及其自然时间轴；废弃 C/A/B 塞槽和超槽回退前提，保留峰值修复、禁截断及 VAD/TTS 全路径卸载。

## 输出契约

- 自然中文 WAV 与中文 SRT，保留各单元自然起止和 `natural_duration`；单元边界 0.3s 基线停顿写入主音频（`--pause` 默认 0.3，Lead 批准可配置），T-012 不叠加基线。
- 单元 manifest：字段至少覆盖 `unit_id`（稳定序号，形如 `unit_0001`…）、源起止、自然起止、`natural_duration`、中文 text、英文 text；英文按单元源区间从源 SRT 汇集，并分配稳定 `unit_id`。T-010 不改。
- 持久化 `vad_intervals.json`，记录 VAD 语音/非语音区间，供 T-012 压缩使用。
- 全片峰值扫描、异常句重合成，最终峰值归一 0.7；不得截断音频。
- 生产入口已移除 `plan_fit_slot`/`time_stretch`/`fit_clip` 及 librosa 时间拉伸，塞槽/拉伸代码不复存在。

## 验收项

1. 命令：`python -m pytest -q tests/pipeline/test_tts_natural_units.py`。
   - 断言：按完整单元自然合成，不执行 C/A/B 塞槽或超槽回退；自然中文 WAV/SRT 与自然起止、`natural_duration` 一致，禁止截断。
2. 命令：`python -m pytest -q tests/pipeline/test_tts_unit_manifest.py`。
   - 断言：manifest 覆盖规定字段，`unit_id` 稳定；英文 text 按单元源区间从源 SRT 汇集，中文 text 不被 TTS 改写，T-010 无须承担 unit_id/英文汇集。
3. 命令：`python -m pytest -q tests/pipeline/test_tts_vad_intervals.py`。
   - 断言：`vad_intervals.json` 真实持久化且覆盖语音/非语音区间，可供 Compress 读取；空 SRT 不泄漏裸 `max()` 异常。
4. 命令：`python -m pytest -q tests/pipeline/test_tts_peak.py tests/pipeline/test_model_lifecycle.py`。
   - 断言：异常句重合成、最终峰值 0.7 并保留决策记录；VAD 与 TTS 模型在正常/异常路径均显式释放并清适用缓存，子进程退出作为最终资源边界。
5. 命令：`server/tts/.venv/Scripts/python.exe pipeline/subtitle_to_audio.py --help`。
   - 断言：唯一生产入口可执行；Runner 无需调用 smart_dub，TTS 不做语义改写或缩短。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- 禁止恢复 C/A/B 塞槽、超槽回退、无上限 stretch 或截断；禁止把 smart_dub 作为第二生产入口。
- 禁止修改文本适配槽位；Stage1 仍是唯一语义改写 owner。
- 禁止改动 Stage1、Compress、Render、`pipeline/config.yaml` 或测试。
- 禁止仅以进程正常退出替代代码中的显式卸载/清缓存验收。
