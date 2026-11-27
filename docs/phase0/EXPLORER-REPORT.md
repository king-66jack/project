# Phase 0 摸底报告（explorer 两轮原始汇总）

> 来源：explorer 只读摸底两轮（2026-11-27/28）。Lead 已验收（2026-11-28）。
> 用途：Phase 1 architect 输入。F-xx 由 architect 去重合并进 docs/ISSUES.md（I-xx），MAP 明细合并进 docs/MAP.md；本文件保留作审计底稿。
> 路径相对仓库根 D:\you-can-do-it。

## 第一轮 · MAP

当前为脚本流水线，web/ 仅空占位。

| 阶段 | 输入 → 输出 | 模型/设备 |
|---|---|---|
| 预处理 | MP4 → 16kHz WAV → VAD chunks | Silero VAD |
| ASR | chunk WAV → transcript JSON/full.txt | Qwen3-ASR-1.7B，CUDA 自动 BF16/FP16，device_map="auto" |
| 对齐 | transcript → 词级 JSON/full.json | ForcedAligner-0.6B，同上 |
| mapping/NLP | full.json → annotations/edits/flags | CPU |
| arbitrate | flags → LLM 审计/写回 | Ollama，默认保温 5m |
| split/translate | annotations → cues/en.srt/双语 SRT | CPU + Ollama |
| TTS | 双语 SRT → clips/WAV/retimed SRT | CosyVoice3，CUDA 可用则 CUDA，默认 FP32 |

入口：ASR 为 inference.py 无 CLI；TTS 有 smart_dub.py 与 subtitle_to_audio.py 两套，批处理实际调用后者。环境为 server/asr/.venv、server/tts/.venv。

## 第一轮 · FINDINGS

- **F-01 高｜确认**：TTS 无显式卸载或 empty_cache()；违反 DESIGN §4。证据：pipeline/smart_dub.py:162-267、pipeline/subtitle_to_audio.py:225-279。
- **F-02 高｜确认**：smart_dub 没有真正的 B 时间拉伸；ratio 在 1.0～1.1 时仍可能截断。证据：pipeline/smart_dub.py:192-210。
- **F-03 高｜确认**：实际 TTS 入口默认无上限 stretch，仅 >1.8× 警告；未实现峰值重合成。证据：pipeline/subtitle_to_audio.py:128-155、pipeline/run_tts.bat:15、pipeline/audit_clips.py:23-34。
- **F-04 中｜确认**：Ollama 在异常或 legacy 分支只依赖 keep_alive 过期；跨 ASR/TTS 无统一串行 runner。证据：pipeline/asr/inference.py:1125-1188、pipeline/asr/pipeline/arbitrate.py:1263-1267。
- **F-05 中｜确认**："数值参数唯一来源"不成立：VAD、旧分组、Stage1、TTS 均有硬编码。证据：pipeline/asr/inference.py:67-70、:714-726、pipeline/stage1_segment.py:47-68、pipeline/smart_dub.py:74-106。
- **F-06 中｜确认**：Stage1 直接拼接文本丢标点，且不读取 survey；prompt 未明确禁止吞相邻字幕。证据：pipeline/stage1_segment.py:72-84、:96-108、:146-172。
- **F-07 中｜确认**：19 个测试均属 ASR/文本链；无 TTS、Stage0/1、模型生命周期测试。证据：pytest.ini:1-4、tests/asr/test_arbitrate_runner.py:137-164。（计数口径见调度核对①）
- **F-08 中｜确认**：ASR/Aligner 释放声明属实；ISSUES 中 TTS 卸载、峰值、双 CLI 未编排均属实。证据：pipeline/asr/inference.py:1081-1110、docs/ISSUES.md:54-63。

## 第一轮 · UNKNOWN

8GB 显存实际峰值、Ollama 异常后的驻留时间、最终 FFmpeg 合成入口及 smoke 的真实视听结果，静态代码无法确认。

## 第二轮 · SUPPLEMENT

1. **模型**：Silero VAD 默认设备/dtype 未显式指定，无卸载；CosyVoice3 默认 CUDA/CPU、fp32，ONNX 分别 CPU/CUDA，入口均无卸载。ASR/VAD/Aligner 同在 inference.py 进程顺序执行；TTS 为另一 Python 命令，未找到统一串行 runner。
2. **环境**：ASR 要求 Python≥3.12；锁定 torch 2.6.0、transformers 5.22.2。TTS 无根 pyproject/uv.lock；采用 CosyVoice 源码 sys.path 注入。
3. **CLI**：inference.py 无参数解析，按固定 resource/ 目录批处理；run_tts.bat 实际调用 subtitle_to_audio.py，与 MAP 的 smart_dub 声明不一致。
4. **顶层脚本**：survey 统计、segment 合句、两个 TTS 入口、audit 峰值统计、clone 单句、burst 重复诊断、units 打印；batch 为唯一交互入口。
5. **测试**：19 个测试文件、529 个测试函数；缓存 nodeids 为 542 条，参数化展开是用例数高于函数数的原因，非"19 个测试"。
6. **ISSUES**：I-03 证实（仅统计峰值）；I-05 证实（prompt 无防吞句约束）；I-07 证实（无缩短改写）；残留空 asr 目录证实。

## 第二轮 · 新发现

- **F-09 中｜确认**：文档 TTS 入口与实际 batch 调用不一致。证据：docs/MAP.md:27、pipeline/run_tts.bat:15。
- **F-10 高｜确认**：smart_dub 对 1.0–1.1 倍超槽音频直接截断，却保留原 SRT。证据：pipeline/smart_dub.py:192、:208。
- **F-11 低｜确认**：空 SRT 触发 max() 异常。证据：pipeline/smart_dub.py:152、:242。

## 第二轮 · UNKNOWN

实际显存占用、跨进程并发时的串行保证、当前 NO_PROXY 与 httpx 解析结果、agent 沙箱边界，均无法静态确认。

## 调度核对（Lead 已阅）

1. F-07 计数口径：19 文件 / 529 函数 / 参数化展开 542 用例，与 docs/tasks/T-001-smoke30.md "542 passed" 一致，无矛盾。
2. 核心风险簇：两条 TTS 路径均不满足 SPEC "≤1.1× 硬拉伸" 红线（批处理无上限 F-03；smart_dub 截断且保留原 SRT F-02/F-10），且 docs/MAP.md 入口声明错误（F-09）。Phase 1 统一 runner 须先裁决唯一 TTS 路径。
3. 证据缺口：二轮补充第 1/2/4 项部分条目未附行号（VAD/CosyVoice 加载点、环境版本、脚本登记）；任务卡落地前由 pipeline/reviewer 补证。
4. 合并提示：F-06 与 I-04/I-05/I-06 重叠，F-03 与 I-02/I-03 相关；architect 合并时去重并保留 F↔I 编号映射。