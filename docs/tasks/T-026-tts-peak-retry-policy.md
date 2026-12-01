# T-026 TTS 峰值重试保守策略（0.95 / 1 次）

> 修订冻结 2026-11-28，Lead 批准保守方案 2。2026-11-29 Lead 最终 PASS：实现、verify 正式验收、新 Runner 真实 smoke 与本次音频试听均已完成，状态改 DONE。

- **ID**：T-026
- **标题**：TTS 峰值重试阈值 0.95 与每单元最多重试 1 次
- **负责 agent**：pipeline（正式测试归 verify）
- **改动边界**：只改 `pipeline/config.yaml` 的 `stage2_dub.peak_fix_threshold/peak_fix_retries`（含对应注释）与 `pipeline/subtitle_to_audio.py` 的必要读取/校验。不改 `peak_target`、其他 `stage2_dub` 参数、其他配置段、`server/`、`web/`、`tests/`、环境或 lock。
- **依赖**：T-008、T-025 均 DONE；T-026 实现 → verify 正式验收 → 新 Runner 真实 smoke → Lead 试听，串行收口，跑模型步骤不得并行。
- **输入**：`docs/SPEC.md` §6；`docs/DESIGN.md` §5.11；`pipeline/config.yaml` 的 `stage2_dub`；`pipeline/subtitle_to_audio.py` 的 `load_dub_config/_peak_fix/run_natural_units/main`。
- **状态**：DONE（2026-11-29 Lead 最终 PASS；本次真实 smoke 音频试听通过）

## 目标

仅收紧 TTS 峰值重试的触发与预算，减少峰值处于 0.85–0.95 区间时的额外合成；保留既有最低峰值 take 选择、全片统一归一和完整语义单元自然 TTS，不放宽爆音、截断、时间轴或资源生命周期红线。

## 冻结契约

- `stage2_dub.peak_fix_threshold`：**0.85 → 0.95**；`peak_fix_retries`：**2 → 1**；`peak_target`：**0.7 不变**。三个值仍从 `stage2_dub` 读取，不新增 CLI 参数或代码默认值。
- 峰值按每个完整语义单元的原始合成 take 计算，比较发生在单元内后处理与全片归一之前。当前配置下 **peak≤0.95（含等值）不重试；peak>0.95 恰好重试 1 次**。初次合成不算 retry，每单元总合成次数最多 **2**。
- `peak_fix_attempts` 是重试次数，当前配置下只能为 **0 或 1**；`peak_trace` 长度对应为 **1 或 2**。每个单元独立计数，不能把全片重试预算挪用给其他单元。
- 只保留原始峰值最低的 take：重试更低则替换，更高则保留先前 take，并列保留先合成者。一次重试后无论是否仍 >0.95 都停止；仍超限时保留最低 take 并继续全片归一，不得追加重试、截峰、截断、丢句或判失败。
- 完整单元、既有两层停顿及 T-022 安全拼接完成后，对主音频执行**一次**全片峰值归一，目标 **0.7**，全片共用一个 gain；不得逐单元/逐 take 归一、把 0.7 当重试阈值或改变采样数/自然时长。继续使用既有 `decisions.config/peaks/units/peak_trace` 审计实际配置、重试次数、take 峰值与 gain。
- `load_dub_config` 对三个 peak 键做必要校验：缺文件/缺段/缺键，阈值或目标为布尔、字符串、非有限值、非 `(0,1]`，`peak_target>peak_fix_threshold`，或 retries 为布尔、非整数、负数，均在加载模型前抛 `ValueError`；不得回退 0.85/2/0.7，不得静默截断或强转非法值。
- 完整语义单元自然中文 TTS、Stage1 唯一改写 owner、不改文本、manifest/`vad_intervals.json`、两层停顿与安全拼接、Compress/Render 时间轴、8GB GPU 模型串行及 VAD/TTS 正常/异常路径显式卸载均不变。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_tts_peak.py`。
   - 断言：仓库配置为 0.95/1/0.7；可控峰值序列覆盖 **0.95 不重试、刚高于 0.95 重试 1 次**；调用次数分别为 1/2，`attempts=0/1`、trace 长度为 1/2。
   - 断言：重试峰值更低/更高/并列时分别选择重试/先前/先前 take；重试后仍 >0.95 时没有第 3 次合成；各单元预算独立。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_tts_peak.py -k "config or normalize or decisions"`。
   - 断言：缺键、布尔/字符串、NaN/Inf、0、>1、目标大于阈值、retries 非整数/负数均在模型加载前受控失败；主音频只全片归一一次，`after_normalize≈0.7`、gain 共用、采样数/自然时长不变，审计记录真实配置与 take 序列。
3. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_tts_natural_units.py tests/pipeline/test_tts_unit_manifest.py tests/pipeline/test_tts_vad_intervals.py tests/pipeline/test_model_lifecycle.py tests/pipeline/test_pause_clamp.py tests/pipeline/test_compression_regressions.py tests/pipeline/test_subtitle_density_gate.py`。
   - 断言：完整单元自然 TTS、文本不改、禁截断、manifest/VAD、两层停顿与 T-022 安全拼接、Compress/Render 时间轴及 VAD/TTS 显式卸载无回归。
4. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：全量无失败，T-026 新增边界测试通过且既有用例无回退；skip 不得计作通过。T-025 的 **695 passed / 30 skipped** 仅作变更前基线，不要求新增测试后总数仍为 695。
5. 命令：`STUDYHACK_RUN_REAL_SMOKE=1 server/asr/.venv/Scripts/python.exe -m pytest -q -s tests/e2e/test_runner_real_smoke.py`。
   - 断言：使用新 Runner、真实模型和新作业产物完成真实全链，不复用旧手工产物；`tts_decisions.json` 记录 0.95/1/0.7，每单元 `peak_fix_attempts≤1`、trace 长度≤2，最终峰值约 0.7；manifest/VAD、最终时间轴、抽帧字幕及 GPU 串行/卸载均通过。随后用 `STUDYHACK_REAL_EVIDENCE=<本次新 run 目录>` 运行 `tests/e2e/test_tts_quality_real.py` 审计真实产物。
6. Lead 试听：试听**本次真实 smoke** 的自然 WAV 与成片；有同源旧策略证据时做 A/B，但旧产物不得替代新 smoke。
   - 断言/记录：无可听爆音、截断、语义缺失或异常拼接；0.85–0.95 区间不再触发重试且无可听质量回退；记录实际重试单元数与峰值 trace，若真实样片未出现 >0.95 不得伪造触发证据，边界由自动测试覆盖。Lead 试听 PASS 是 DONE 的必要条件。

**正式测试只由 verify 写入 `tests/`；pipeline 禁写测试。Lead 已于 2026-11-29 最终确认 DONE。**

## 收口证据（2026-11-29）

- **自动验收**：`server/asr/.venv/Scripts/python.exe -m pytest -q` 全量 **758 passed / 30 skipped**；skip 不计通过。`tests/pipeline/test_tts_peak.py` 覆盖 0.95 等值不重试、刚高于 0.95 恰好重试 1 次、每单元总合成≤2、`attempts∈{0,1}`、低/高/并列 take 选择、重试后仍超限即停止、全片一次归一 0.7 与 gain 共用、peak 配置非法值受控失败；完整单元、manifest/VAD、两层停顿与安全拼接、Compress/Render、8GB GPU 串行及 VAD/TTS 显式卸载无回归。
- **真实 smoke**：`STUDYHACK_RUN_REAL_SMOKE=1 server/asr/.venv/Scripts/python.exe -m pytest -q -s tests/e2e/test_runner_real_smoke.py` 使用新 Runner、真实模型和新作业产物；新 run 为 `tests/.real_t007/20261129T081521-26566978`，job `20261129161522-aa4bc421`。最终峰值约 **0.7**、重试 **0**，GPU allocated **3482353152→25559040**。
- **触发边界**：本次真实样片未出现 >0.95，实际重试为 0；未伪造真实触发证据，0.95 等值与刚高于 0.95 的边界由自动测试覆盖。
- **Lead 试听**：本次 T-026 真实 smoke **PASS**，Lead 明确“音频通过”。
- **环境限制**：API unittest 因环境缺 `httpx` 记 **INCONCLUSIVE**，不计为通过；未修改环境或 lock。
- **写边界**：本次收口只改 `docs/`，未改业务代码、环境或 lock，未提交 git。

## 禁止事项

- 禁止改 `peak_target=0.7`、最低峰值 take、全片一次归一、完整语义单元自然 TTS、8GB GPU 串行或 VAD/TTS 显式卸载。
- 禁止恢复 C/A/B、超槽回退、截断、截峰、逐单元归一、旧 SRT 复用或追加隐式重试。
- 禁止改其他配置段、业务模块、环境、lock、依赖或根文件；本轮 architect 只写 `docs/`。
- 禁止以 mock、旧产物或仅凭自动测试替代真实 smoke 与 Lead 试听；收口门满足前禁止标 DONE。
