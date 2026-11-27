# T-008 TTS 入槽质量与 VAD/TTS 卸载

- **ID**：T-008
- **标题**：TTS 入槽质量与 VAD/TTS 卸载
- **状态**：TODO
- **负责 agent**：pipeline
- **并行组**：G0→G1 串行桥，必须先于 T-011
- **改动边界**：只写 `pipeline/subtitle_to_audio.py`、`pipeline/smart_dub.py`、`pipeline/asr/inference.py:141-187` VAD 段及所属 TTS 辅助代码；不改 Stage1 文本逻辑、Render 或 `pipeline/config.yaml:38-46`，不得写 `tests/`。
- **依赖**：T-010；与 `pipeline/` 其他卡串行派发。
- **输入**：`docs/SPEC.md` §6（质量红线）；`docs/DESIGN.md` §4（模型生命周期）、§5（TTS/Stage1）；`docs/ISSUES.md` I-02/I-03/I-08/I-12。

## 目标

以 `subtitle_to_audio.py` 为唯一生产入口，借鉴 smart_dub 策略但消除截断与无上限拉伸，落实 C/A/B、峰值修复和 VAD/TTS 全路径卸载。

## 验收项

1. 命令：`python -m pytest -q tests/pipeline/test_tts_fit_slot.py`。
   - 断言：C 为自然时长入槽；A 仅用合法间隙且不重叠/不越界；B 对音频执行**真实拉伸**且仅 `1.0<ratio≤1.1`，以输出音频实测时长验证，禁止只改 ratio 标签。
2. 命令：`python -m pytest -q tests/pipeline/test_tts_no_truncation.py`。
   - 断言：禁止截断、无上限 stretch、截断留旧 SRT；仍超槽返回 Runner 可处理的明确结果，最终 retimed SRT 与最终音频逐句一致；空 SRT 不泄漏裸 `max()` 异常。
3. 命令：`python -m pytest -q tests/pipeline/test_tts_peak.py`。
   - 断言：扫描全片峰值，异常句触发重合成，最终峰值归一 0.7，保留决策记录。
4. 命令：`python -m pytest -q tests/pipeline/test_model_lifecycle.py`。
   - 断言：`inference.py:141-187` VAD 段用后卸载；`smart_dub.py:145,158-166` 与 `subtitle_to_audio.py:164-166,205-225` 两入口加载点对应模型在正常/异常路径均释放并清适用缓存。
5. 命令：`server/tts/.venv/Scripts/python.exe pipeline/subtitle_to_audio.py --help`。
   - 断言：唯一生产入口可执行；Runner 不需调用 smart_dub；TTS 不做语义改写或缩短。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- 禁止把 smart_dub 恢复为第二生产入口，禁止照搬其截断缺陷。
- 禁止修改文本解决超槽；缩短只能由 Runner 调 Stage1。
- 禁止改动 Render、`pipeline/config.yaml:38-46` 或 Stage1 所属段落。
- 禁止仅以进程正常退出替代代码中的显式卸载/清缓存验收。
