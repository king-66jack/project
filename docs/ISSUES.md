# 已知问题清单（语音生成流水线）

> 来源：根目录历史报告与 `docs/phase0/EXPLORER-REPORT.md`。当前代码以本清单为准；F 编号保留作审计证据索引。
> 状态口径：待修 / 已归卡 / 已修验收 / 已修文档 / 已还原。冻结日期：2026-11-28。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**

## F ↔ I 映射表

| Findings | Issues | 处理 |
|---|---|---|
| F-01 + VAD 无卸载 | I-08 | T-008 |
| F-02、F-03、F-10 | I-02（F-03 的峰值证据同时归 I-03） | T-008 |
| F-04 | I-09 | T-009、T-004 |
| F-05 | I-10 | T-009，专项段归 T-008/T-010/T-011 |
| F-06 | I-04、I-05、I-06 | T-010 |
| F-07 | I-11 | 各卡由 verify 补测，T-007 汇总 |
| F-08 | 不新增 Issue，仅作证据 | 证实 ASR/Aligner 释放及既有问题 |
| F-09 | 文档入口错误，不新增运行时 Issue | 已修 MAP，见迁移记录 |
| F-11 | I-12 | T-008 |
| 最终合成缺失 | I-13 | T-011 |
| 配音割裂、死时间、衔接不理想 | I-14 | T-012（compress），T-008 提供自然 TTS/manifest/VAD 输入 |

## I-01 主配音脚本曾丢失
- 状态：已还原。
- 现象：`smart_dub.py` 一度丢失，1232 条产物无法复现。
- 现状：已还原并迁入 `pipeline/smart_dub.py`，编译通过。
- 动作：保持入库；当前仅作策略参考，唯一生产入口为 `pipeline/subtitle_to_audio.py`。

## I-02 硬压无上限、截断与旧 SRT（音色发飘根因）
- 状态：已修验收（T-008 DONE）：生产入口完整单元自然 TTS，无塞槽/超槽回退/无上限 stretch，无截断与旧 SRT 残留。
- 位置：`pipeline/legacy/batch_dub.py`、`pipeline/smart_dub.py:192-210`、`pipeline/subtitle_to_audio.py:128-155`。
- 现象：legacy 无上限硬压；smart_dub 的 B 不真实且可能截断；实际入口无上限 stretch；截断后保留原 SRT。
- 动作：生产入口改为完整单元自然 TTS，废弃 C/A/B 塞槽、超槽回退和无上限 stretch；禁止截断和旧 SRT 残留，自然时间轴交 T-012 压缩。

## I-03 无峰值检测/修复（爆音）
- 状态：已修验收（T-008 DONE）：峰值扫描+异常句重合成，最终峰值归一 0.7。
- 现象：全片 19 句 peak>0.9、6 句 peak=0.99，8:03 附近爆音命中 line 140；F-03 同时证实实际入口未实现峰值重合成。
- 定位：TTS 偶发异常，重合成可修。
- 动作：峰值扫描 + 异常句重合成，最终 peak 归一到 0.7。

## I-04 Stage1 合句丢标点、文本粘连
- 状态：已修验收（T-010 DONE）：合句保留句末标点，回归样例通过。
- 位置：`pipeline/stage1_segment.py` 的 `rule_merge`。
- 后果：标点丢失，TTS 断句错误。
- 动作：合并时保留句末标点；F-06 为确认证据。

## I-05 LLM prompt 吞相邻字幕
- 状态：已修验收（T-010 DONE）：prompt 含“保留标点、不吞相邻字幕”约束，吞句回归样例通过。
- 位置：`pipeline/stage1_segment.py` 的 LLM prompt。
- 现象：实测把下一句“好”吞进上一句。
- 动作：prompt 增加“保留标点、不吞相邻字幕”约束；F-06 为确认证据。

## I-06 Stage1 参数拍脑袋，与实测脱节
- 状态：已修验收（T-010 DONE）：参数从 survey 实测读取，缺失 survey 明确失败。
- 现象：150 字/25 秒上限、间隔<0.6s 规则为猜测值。
- 事实：Stage0 实测语速 3.45 字/秒，非拍脑袋的 5 字/秒。
- 动作：参数从 `workspace/*/survey.json` 读取；F-06 为确认证据。

## I-07 缺改写缩短逻辑
- 状态：已修验收（T-010 DONE）：按 survey 语速预算改写缩短，保术语/数字/限定条件。
- 现象：译文本放不进字幕槽的问题仍未解决。
- 动作：Stage1 增加语义改写缩短，按 survey 语速预算，保留术语/数字/限定条件；Stage1 为唯一 owner。

## I-08 VAD 与 TTS 模型无显式卸载
- 状态：已修验收（T-008 DONE）：正常/异常路径显式释放并清缓存；真实回归显存 4905→44MiB。
- 证据：F-01 及第二轮补充；`pipeline/asr/inference.py:141-187` VAD 段无卸载；TTS 加载点为 `smart_dub.py:145,158-166`、`subtitle_to_audio.py:164-166,205-225`。
- 动作：正常和异常路径均释放模型、清理适用缓存；子进程退出作为最终资源边界。

## I-09 Ollama 驻留与跨阶段无统一串行 Runner
- 状态：已修验收（T-009、T-004 DONE）：Ollama 全分支 `keep_alive=0`；单线程 Runner 串行驱动双 venv，进程树取消实测 PASS。
- 证据：F-04；异常或 legacy 分支只依赖 keep_alive 过期，ASR/TTS 无统一串行 runner。
- 动作：Ollama 请求 `keep_alive=0`；单线程 Runner 串行驱动双 venv 子进程，取消终止进程树。

## I-10 数值参数未收口
- 状态：已修验收（T-009 DONE，专项段 T-008/T-010/T-012/T-011 DONE）：所属数值入 config，`stage3_compress` 段落地，Render 段归 T-011 修正。
- 证据：F-05；VAD、旧分组、Stage1、TTS 存在硬编码。
- 动作：所属范围数值参数从 `pipeline/asr/config.yaml` 读取；T-009 禁止改 `pipeline/config.yaml:38-46`，该 Render 段归 T-011；新增 `stage3_compress` 段及批准默认阈值归 T-012。

## I-11 TTS、Stage0/1 与模型生命周期测试缺失
- 状态：已修验收（各实现卡及 T-007 DONE）：全量 `python -m pytest -q` 612 passed / 9 skipped，含真实回归。
- 证据：F-07；计数口径为 19 个测试文件、529 个测试函数、参数化展开 542 用例，并非“19 个测试”。
- 动作：verify 在 `tests/` 补 Stage0/1、TTS、生命周期、Runner/API/Render/前端测试；T-007 用新 Runner 真实回归。

## I-12 空 SRT 触发 max() 异常
- 状态：已修验收（T-008 DONE）：空字幕受控处理，不泄漏裸 `max()` 异常。
- 证据：F-11；`pipeline/smart_dub.py:152,242`。
- 动作：生产入口对空字幕给出受控结果或明确任务错误，不得泄漏裸 `max()` 异常。

## I-13 最终 Render 烧录与校验缺失
- 状态：已修验收（T-011 DONE）：英上中下直接烧录、编码契约与抽帧验收通过；三时长两两差 0.009s≤0.04s（25fps 1 帧）。
- 证据：Phase 0 静态摸底未确认最终 FFmpeg 合成入口；冻结契约要求直接烧录而非 mov_text。
- 动作：实现英上中下烧录、编码契约及抽帧字幕验收；Render 仅按压缩图 mux 无声压缩片、最终 WAV 与 retimed 双语字幕，删除 `apad` 静音补足。ffprobe 校验成片视频/音频/容器/最终 WAV 与压缩图终点两两差≤1 输出帧，不比较源时长；`pipeline/config.yaml:38-46` 同步修正。

## I-14 配音割裂、死时间与衔接不理想
- 状态：已修验收（T-012 DONE；T-008 提供前置自然音频与区间数据）。
- 现象：旧塞槽与保源时长方向造成配音割裂、死时间及单元衔接不理想。
- 动作：主链改为完整单元自然 TTS → compress → render；T-008 持久化自然单元 manifest（`unit_0001`…）和 `vad_intervals.json`，并在主音频写入单元边界 0.3s 基线停顿；T-012 以连续压缩图处理纯空白、语音+静态、语音/非语音运动时间段，运动限速≤1.2x，仅极长空白裁切，仅补运动限速超额静音、不叠加基线、不拉伸音频；零源自然间隙以冻结帧（末帧 tpad clone）承载；显示级再切分产出英中成对 sub-cue，单元 span 与时间轴不变。
- 验收：压缩映射连续、最终时间轴一致（三时长两两差 0.009s≤0.04s）且无 CUDA；阈值采用 Lead 批准默认值，可配置，实现时验证。

## 数据基线（Stage0 实测）
- 字幕 1232 行 / 11931 中文字 / 语速 3.45 字/秒。
- 视频 4087s / CFR 25fps / 1280x720。
- 配音峰值 0.99（19 句需修）。

## F-08 证据保留

F-08 证实 ASR/Aligner 释放声明以及 TTS 卸载、峰值、双 CLI 未编排问题，不独立新增 Issue。证据位置：`pipeline/asr/inference.py:1081-1110` 与本文件历史待处理记录。

## 2026-11-27 工程迁移记录

### 已完成
- `asr/` 环境迁入 `server/asr/`。
- `tts/` 环境、CosyVoice 与音色迁入 `server/tts/`。
- `pipeline/asr/tests/` 迁入 `tests/asr/`，新增根 `pytest.ini`。
- TTS 相关脚本与配置已改用 `server/tts/`。
- 8 个 Qoder agent 的路径边界已与目录对齐。

### 历史待处理快照
- TTS 缺少显式模型卸载与显存清理。
- TTS 峰值检测/重合成尚未实现。
- 两个 CLI 尚未由统一 runner 编排。
- 后端 API、任务队列、文件管理尚未实现。
- 前端尚不存在。
- agent 的目录边界仍依赖提示词，不是工具层硬沙箱。
- 根目录残留空 `asr/`，因 Windows/Qoder 目录句柄锁定暂未删除。
- 当前 `NO_PROXY` 含 `[::1]`，httpx 0.28.1 会抛 `Invalid port: ':1]'`；运行 Ollama 调用前需临时设置 `NO_PROXY=localhost,127.0.0.1`。
- 30 秒样例英文 SRT 存在跨 cue 句子切分，中文译文出现语义错位（第 6/7 条）；链路可跑通但翻译质量需后续处理。

## 2026-11-28 契约迁移记录

- F-09 已修文档：`pipeline/run_tts.bat:15` 实际调用 `pipeline/subtitle_to_audio.py`；MAP 已修正，冻结后唯一生产入口仍为该脚本。
- F-01～F-13 所述问题已按上表去重归卡；F-08 仅保留证据，F-09 仅修 MAP。
- 新增 I-08～I-13；既有 I-01～I-07 与 2026-11-27 迁移记录保留。
- Web、Runner、Render、质量红线及写边界以冻结 SPEC/DESIGN/TASKS 为准。
- 2026-11-28 修订冻结：新增 I-14 并映射 T-012；I-02/I-13 改按自然 TTS、压缩时间轴及新时长不变量处理，历史证据保留。

## 2026-11-30 任务永久 cancelling 与删除 409（关联 T-032）

- 任务 `20261130001528-f293baa8`：2026-11-30 机器死机时有任务处于取消流程，重启后 `job.json` 状态停留在 `cancelling`，没有启动恢复，导致该任务永久 409 `job_not_deletable`，用户无法删除整个作业目录。
- 根因：`cancelling` 只在进程内由 cancel 流程推进到 `cancelled`；进程异常退出后无启动 reconcile，`DELETE` 又对所有 `cancelling` 一律拒绝，形成不可恢复状态。
- 修复归属：**T-032 启动 reconcile 与孤儿 cancelling 删除**（见 `docs/tasks/T-032-startup-reconcile-cancelling.md`、DESIGN §7.3/§7.7/§9 增补）。启动时对 `cancelling` 判定是否仍有活跃 runner/子进程：真活跃（命令行含任务/runner 标记且启动时间合理，不看 PID 单值）保持 `cancelling` 并 409、不杀进程；不活跃（含 PID 被复用）落 `cancelled`，随后可按终态删除。状态枚举仍为 6 值，不新增 `interrupted`。
- 现状：本条目仅补记录，不改写历史行；修复验收由 verify 在 `tests/` 完成后回填证据。
