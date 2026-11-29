# T-022 单元内停顿硬零拼接与误插入修复

- **ID**：T-022
- **标题**：修复 intra 后处理硬零拼接、语音中误插入与咔哒/卡顿
- **状态**：DONE
- **负责 agent**：pipeline
- **改动边界**：只写 `pipeline/`；聚焦 `pipeline/subtitle_to_audio.py` 的 intra 后处理及其必要配置。不改 `server/`、`web/`、`tests/`、`docs/`。
- **依赖**：无（bug 优先，可与前端卡并行；同目录写冲突由调度串行）。
- **输入**：`docs/SPEC.md` §6；`docs/DESIGN.md` §5、§6；`pipeline/subtitle_to_audio.py:708-818`；`workspace/t014_intra/t022_ab/`（只读 A/B 证据）。

## 根因证据（Lead 提供）

- `workspace/t014_intra/after_compress/final.wav` 在 **252.598042–252.748042s** 出现 **150ms 纯零**，出口跳变 **0.075376**。
- 同源旧/新产物在 **64.0305s** 边界的跳变由 **≤0.0008** 增至 **0.283149**。
- `pipeline/subtitle_to_audio.py:708-818` 只取单个最低幅度采样点，随后直接 `np.zeros`，无淡化；`source_gap=0` 仍会得到停顿下限并被强制插入。

## 修复契约

- 仅在**真实低能量静音且 `source_gap>0`** 时插入或抬高 intra 停顿；`source_gap=0` 不得强制 floor/insert。
- 落点必须同时检查两侧低能量窗口，不得以单个采样最低点证明可安全插入；不得在活跃语音中插入停顿。
- 静音与单元拼接使用 **5–10ms 交叉淡化或低电平底噪**，禁止硬零拼接；淡化不得改变两层停顿目标或最终时长不变量。
- 先关闭 intra 做 A/B，再开启修复后的 intra 对比；保留原两层停顿策略目标，**不恢复旧 `collapse_long_silences`**。
- 只使用短样例与已有产物验证，不跑长视频或 GPU 合成。

## 验收项

1. 命令：用 `server/tts/.venv/Scripts/python.exe` 对 `workspace/t014_intra/` 已有短单元音频分别执行 intra 关闭/开启的 A/B，并扫描 `after_compress/final.wav` 的零窗与边界跳变。
   - 断言：复现并修复 150ms 硬零、64.0305s 跳变和 `source_gap=0` 误插入；插入点两侧均为低能量窗口，无活跃语音中停顿。
2. 命令：对修复前后短样例做听音与波形/边界指标对比，输出证据。
   - 断言：杂音与卡顿消除或显著下降；静音/单元拼接无硬零，存在 5–10ms 交叉淡化或低电平底噪。
3. 命令：检查 intra 开/关短样例的停顿审计与最终时间轴。
   - 断言：单元间 `clamp(源间隙×0.40, 0.30s, 1.20s)`、单元内 `clamp(源静音×0.40, 0.15s, 1.20s)` 公式不变；成片视频/音频/容器/最终 WAV/压缩图终点仍满足两两差≤1 输出帧。

## 完成证据（Lead 试听通过）

- A/B 音频、决策与指标：`workspace/t014_intra/t022_ab/ab_off.wav`、`ab_on.wav`、`ab_on.decisions.json`、`ab_metrics.json`、`raw_ab_metrics.json`、`targeted_fix_metrics.json`、`waveform_comparison.png`。
- Lead 已试听通过，状态校准为 DONE；正式自动回归由 verify 在 T-019 补，不在本卡写测试。

## 禁止事项

- 禁止改 `server/`、`web/`、`tests/`、`docs/`；禁止写测试（由 verify 在 T-019 或后续验收卡补）。
- 禁止恢复 `collapse_long_silences`、改变两层 clamp 公式或最终时长不变量。
- 禁止跑长视频/GPU 合成；禁止只修表象而保留单点落零、语音中插入或硬零拼接。
