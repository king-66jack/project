# 架构设计

> **冻结 2026-11-28，Lead 批准**。本文件同时是后端、Runner、前端及 design-review 的视觉契约。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**
> **修订冻结 2026-11-28（Phase 2），Lead 批准：音色管理/历史任务/刷新恢复/两层停顿策略/前端视觉精修。**
> **修订冻结 2026-11-28，Lead 批准：前端多视图信息架构（T-021）与 intra 停顿伪影修复（T-022）。**
> **修订冻结 2026-11-28，Lead 批准：T-021/T-022 收口，新增长字幕对话区（T-023）与独立 demo 站（T-024）。**
> **本轮 Lead 批准：T-020 布局骨架与视觉重做；§8 改用单一滚动 owner、媒体优先、紧凑产物与层级去重验收。**
> **本轮 Lead 最终 PASS：T-013/T-015/T-014/T-016/T-017/T-018/T-019 改 DONE；T-020 已 DONE，不改。Phase 2 任务链闭合；T-025 当时未纳入，现按后续独立批准建立 POST-P2 链。**
> **修订冻结 2026-11-28，Lead 批准：新增 T-025 字幕密度与显示时长硬门，见 §5.10、§9、§10；初版 TODO，本轮 Lead 最终确认改 DONE。**
> **修订冻结 2026-11-28，Lead 批准保守方案 2：新增 T-026 TTS 峰值重试策略调整，见 §5.11、§10；初版 TODO。**
> **2026-11-29 Lead 最终 PASS：T-026 改 DONE；本次真实 smoke 音频试听通过，verify 自动验收与新 Runner 真实链路均已收口。**
> **本轮 Lead 批准：新增 T-027 完整语义单元翻译（§5.12）、T-028 Electron 桌面壳（§11.1）、T-029 无 uv ResourceManager（§11.2）；初版均 TODO。**
> **2026-11-29 Lead 最终 PASS：T-027 改 DONE，Lead 确认“翻译通过了”；T-028/T-029 保持 TODO。**
> **修订冻结 2026-11-30，Lead 批准：新增 T-030 语义单元数字多重集与字面锚顺序门（§5.12 增补）、T-031 TTS 单元最短 0.8s 复用字幕门键（§5.10 职责句 + §5.13）、T-032 启动 reconcile 与孤儿 cancelling 删除（§7.3/§7.7/§9 增补）；三者初版 TODO。**
> **2026-11-30 Lead 拍板：数字门只按多重集值+次数（顺序由术语锚与 cue 边界投影保证）；T-031 复用 `stage3_compress.subtitle_gate.min_duration_seconds`，不新增第二份 0.8；T-032 活跃判定须核实命令行含任务/runner 标记且启动时间合理（防 PID 复用），真活跃不杀、保持 cancelling 并 409；`docs/ISSUES.md` 补记 `20261130001528-f293baa8` 死机永久 cancelling 问题，不改历史行。**
> **修订冻结 2026-12-02，Lead 批准（T-038～T-044）：安装目录仅 `runtime\`、`models\` 可写；两目录并列落 `<安装目录>` 且与数据目录分离；`STUDYHACK_RUNTIME_ROOT` 仅开发态生效、安装态固定根；`appId=com.dubstudio.desktop`、可见品牌 DubStudio、内部标识冻结、新旧版并存；①只剩只读旧数据提示；卸载保留 runtime/models；首装 pip 注入 `setuptools<81` constraint 并保留失败包名。见 §2、§9、§10、§11.1、§11.2 及新增 §11.3。**

## 1. 总体架构与进程模型

```text
Electron（web/desktop/，渲染现有 web/dist）
  → http://127.0.0.1:<随机本地端口>（同源静态页 + /api，每轮随机令牌）
  FastAPI + Uvicorn，单 worker（server/ sidecar，API 不载模型）
  → HTTP / SSE
  → 内存 FIFO + resource/jobs/{id}/job.json
单线程 Runner
  → server/asr/.venv 子进程：ASR（VAD/ASR/Aligner）→ Stage0 survey → Stage1 / Ollama 调用
  → server/tts/.venv 子进程：pipeline/subtitle_to_audio.py（完整单元自然 TTS）
  → Compress：pipeline/stage3_compress.py（纯 CPU 运动分析/时间压缩）
  → Render / FFmpeg / FFprobe（仅烧录/mux）
```

- 同一时刻仅运行一个任务；ASR/TTS 子进程串行，退出即卸载对应模型。图中 `server/asr/.venv`、`server/tts/.venv` 为开发/旧启动路径；桌面安装版的用户数据 runtime 路径见 §11.2。
- API 进程只负责校验、任务状态、事件和白名单文件服务，不导入或加载推理模型。
- Ollama 请求使用 `keep_alive=0`；8GB 显存约束下不允许模型并行常驻。
- SSE 提供任务进度，免长任务轮询；取消写 `cancel.flag` 并终止当前子进程的 Windows 进程树。
- TTS 唯一生产入口是 `pipeline/subtitle_to_audio.py`；`smart_dub.py` 仅作历史参考。C/A/B 塞槽、超槽回退和 `apad` 静音补足废弃，主链为完整单元自然 TTS → compress → render。
- Electron 主进程持有每轮随机端口/令牌并启动 Python sidecar；renderer 只访问该同源端点。正常退出、崩溃、取消和 Windows 会话结束时必须清理 sidecar 及其 Runner/推理子进程树，不得遗留孤儿进程。
- 翻译在 Stage1 后、TTS 前按 §5.12 以完整语义单元进出 LLM；失败在 `stage1` 收敛，不进入 TTS/Compress/Render。

## 2. 目录布局与写边界

```text
pipeline/                  ASR、Stage0/1、TTS、Compress、Render 实现
server/                    FastAPI、Runner、安装启动脚本、双 venv、ResourceManager
web/                       React + TS + Vite 真实端与独立 demo 双入口
  demo/                    demo 独立壳、内置只读数据与本地样片；输出 dist/demo/
  desktop/                 Electron 主进程、preload、sidecar 生命周期与打包配置
resource/jobs/{id}/
  input/                   原始上传
  work/                    阶段中间产物、cancel.flag
  output/                  最终视频、SRT、WAV
  job.json                 任务权威状态与文件清单
  events.jsonl             顺序事件审计
resource/voices/{voice_id}/  用户上传音色（prompt.wav + prompt.lab + voice.json），API 生成
models/                    本地模型权重
server/asr/.venv/          ASR 独立环境
server/tts/.venv/          TTS 独立环境、CosyVoice 与音色
tests/                     verify 独占验收测试
docs/                      architect 独占契约与任务卡
```

写边界铁律：pipeline 只写 `pipeline/`，backend 只写 `server/`，frontend 只写 `web/`，verify 只写 `tests/`，architect 只写 `docs/`。实现 agent 不得写测试；验收测试由 verify 在 `tests/` 落地。T-024 仅可写 `web/demo/` 与 `web/vite.config.ts`；demo 与真实端不得共享生产 client 或生产壳，backend 零配合。

**桌面安装态布局〔2026-12-02 T-038～T-042 增补；不重开开发态语义〕**：

```text
<安装目录>/
  DubStudio.exe, resources/{server,pipeline,python,ffmpeg,app.asar}   只读（Users RX）
  runtime/{server,asr,tts,logs,cache}                                 可写（Users Modify）
  models/                                                             可写（Users Modify）
<数据目录>/jobs、voices                                               可写（用户自选）
%APPDATA%/DubStudio/{settings.json,onboarding.json}                      用户数据（T-041 收敛；旧 studyHack 不读取）
```

- 开发态目录布局（`resource/`、`server/*/.venv`、`models/`）不变；上表仅约束安装态。
- 升级/覆盖安装重套 ACL 且不重置 `runtime/`、`models/`；卸载只删代码载荷、保留两目录（T-042）。
- 任何对只读区的写入必须受控失败 `install_dir_readonly`；安装态根解析只允许 T-040 的单一真源。
T-027 的算法实现归 `pipeline/asr/`，backend 仅在 `server/` 做必要失败/接线；T-028 Electron 壳只写 `web/desktop/`，同源托管与 sidecar 接线只写 `server/`；T-029 ResourceManager 只写 `server/`，pipeline 仅允许必要路径/配置适配。YouDub-Desktop 只作为分层参考，不得复制代码、视觉 token 或界面结构。

配置分工：`pipeline/asr/config.yaml` 是 ASR 链数值参数唯一来源；`pipeline/config.yaml` 是顶层阶段配置，其中 `stage2_dub.peak_fix_threshold/peak_fix_retries` 归 T-026（`peak_target=0.7` 保持不变），`stage3_compress` 段归 T-012，新增 `stage3_compress.subtitle_gate` 归 T-025，`stage4_render`（`:38-46`）烧录段归 T-011。**〔2026-11-30 T-031 增补；DONE 不重开原段落语义〕**`stage3_compress.subtitle_gate.min_duration_seconds` 同时是上游 TTS 单元自然时长下限的唯一来源（见 §5.13）；`pipeline/subtitle_to_audio.py` 只读该键，不新增 `stage2_dub` 下限键，也不改写 T-025 阈值。

产物永久保留至用户自删。文件服务只解析作业白名单内的四类最终产物，拒绝目录穿越及任意路径读取。

## 3. 数据契约

所有任务文件契约使用整数 `schema_version: 1`。`job.json` 至少包含：

| 字段 | 类型 | 契约 |
|---|---|---|
| `schema_version` | integer | 固定为 1，不兼容变更须递增并迁移 |
| `id` | string | 服务端生成的任务 ID，同时作为作业目录名 |
| `status` | string | `queued/running/cancelling/succeeded/failed/cancelled` |
| `stage` | string/null | `asr/survey/stage1/tts/compress/render`；未进入阶段为 null |
| `percent` | number | 0–100；单调前进，终态成功为 100 |
| `error` | object/null | 失败时为 `{code,message}`，否则 null |
| `voice_id` | string | 默认 `voice_odette` |
| `artifacts` | array | `{kind,path}` 列表；kind 仅四类下载产物 |

`events.jsonl` 每行至少含 `seq`、`ts`、`payload`，其中 `payload` 与任务查询 API 同构。阶段文件先写同目录临时文件，再原子替换；重试按输入指纹和完整产物跳过已完成阶段，半成品不得视为成功。执行队列在内存中，任务与事件落盘；文件清单不引数据库。

用户上传音色元数据 `resource/voices/{voice_id}/voice.json`（`schema_version: 1`）至少含：`id`（目录名，`voice_` 前缀）、`name`（≤40 字）、`kind: "uploaded"`、`prompt_text`（≤500 字，同步写 `prompt.lab`）、`created_at`。参考音频落 `prompt.wav`（仅 .wav，≤20 MiB，时长 3–30s）。内置音色仍在 `server/tts/voice_*`，`kind: "builtin"`，不落 `resource/voices/`。

## 4. 模型生命周期

- **VAD**：`pipeline/asr/inference.py:141-187` 当前加载后无卸载。契约要求该段使用结束后显式释放 VAD 对象并清理适用缓存，再进入后续模型阶段。
- **ASR/Aligner**：保持顺序加载与释放，不与 TTS 并行；阶段结束释放 Python 对象并调用适用的 `torch.cuda.empty_cache()`。
- **TTS 加载点**：`pipeline/smart_dub.py:145,158-166` 与 `pipeline/subtitle_to_audio.py:164-166,205-225`。两个入口的模型对象都必须在正常/异常路径退出前释放并清缓存；生产只调用后者，子进程退出作为最终资源边界。
- **Ollama**：仲裁和翻译请求均传 `keep_alive=0`，不得仅依赖默认 5 分钟保温；异常路径同样执行。
- API 与 Runner 主进程不得持有 CUDA 模型；推理只存在于对应 venv 子进程。
- Compress 仅使用 CPU ffmpeg/opencv，不加载 GPU 模型或调用 CUDA，符合 8GB 显存环境。

## 5. 自然 TTS 与 Compress 协同

1. 主链为**完整单元自然 TTS → compress → render**；废弃 C/A/B 塞槽、超槽回退、`apad` 和保源时长旧不变量。Stage1 仍是唯一语义改写 owner，TTS 不改文本、不截断音频。
2. TTS 按完整语义单元自然合成主音频，输出自然中文 WAV/SRT、单元 manifest 和 `vad_intervals.json`。manifest 至少覆盖 `unit_id`（稳定序号，形如 `unit_0001`…）、源起止、自然起止、`natural_duration`、中文 text、英文 text；英文按单元源区间从源 SRT 汇集并分配 `unit_id`，T-010 不改。由此解决 VAD 区间未落盘及 units 无稳定 ID/英文的 UNKNOWN。
3. 按完整语义单元扫描原始合成 take 峰值，仅 **peak>0.95** 的单元最多重合成 **1 次**并保留最低峰值 take；单元拼接后全片统一归一峰值 0.7（T-026，DONE；Lead 试听 PASS）；VAD/TTS 用后显式卸载。
4. Compress 输入源视频、VAD 区间、Stage1 完整单元和 TTS 自然时长/manifest，以 CPU 5fps signalstats/帧差测运动，输出连续压缩图（逐段变速因子）、无声压缩片、最终 WAV 和最终时间轴中/双语 SRT。
5. 纯空白（非语音+静态）默认 8x；仅空白≥30s 才裁切，裁后残留≤2s。语音+静态按配音时长自由变速；配音更长允许视频减速<1x。语音+运动和非语音运动均限速≤1.2x，保护鼠标轨迹上下文。
6. 两层停顿均由 T-008 写入主音频（Lead 批准）：**单元间停顿 = clamp(源间隙 × 0.40, 0.30s, 1.20s)**（已实现，`stage2_dub.unit_pause_ratio/unit_pause_min_seconds/unit_pause_max_seconds`，逐边界计算）；**单元内（源 cue 边界处）停顿 = clamp(源静音 × 0.40, 0.15s, 1.20s)**（方案 a，取代 `collapse_long_silences` 一刀压 150ms 旧策略；后处理安全修复归 T-022）。背景：真实语料 27/28 单元间边界落在 0.30 下限（merge_gap 0.6s 已并 cue），单元内静音被旧策略抹除是“一直说下去”的根因。Compress 仅补运动限速超额静音，不叠加基线、不拉伸音频；静态判定为 YDIF<0.05 持续 3s。8x、30s/2s、0.40/0.30/1.20、0.40/0.15/1.20、YDIF/3s 均为 **Lead 批准默认值，可配置，实现时验证**，压缩侧配置位于 `stage3_compress`（`unit_pause_baseline_seconds` 仅历史记录单元间下限 0.30s，本阶段不重复添加）。
   - **intra 后处理安全约束（T-022）**：仅在真实低能量静音且 `source_gap>0` 时插入或抬高停顿，`source_gap=0` 不得强制 floor/insert；落点须验证两侧低能量窗口，禁止在活跃语音中插入；静音与单元拼接使用 5–10ms 交叉淡化或低电平底噪，禁止硬零拼接或单点最低幅度后直接 `np.zeros`；不得改变两层 clamp 公式与最终时长不变量，也不得恢复 `collapse_long_silences`。
7. Compress 独占时间轴；禁止截断、无上限 stretch、`apad` 静音补足或保留旧 SRT。
8. 零源自然间隙以冻结帧承载：freeze 段取末帧经 tpad clone 撑满自然间隙时长，画面保持上一帧，停顿由 T-008 音频间隙承担，映射仍连续；各段段尾帧数经 tpad/trim 精确对齐压缩图。
9. 显示级再切分：`split_cue_entry`/`_choose_cue_parts`/`_partition_detail` 在单元 span 内把单元级字幕再切为英中成对 sub-cue，切点优先句读边界；配对计时按英中长度比例均值（0.5EN+0.5ZH）分配，音频、压缩图与成片总时长不变。审计含 `count/unit_count/sub_cues_added/split_units/unit_spans_preserved/readability`；`checks.subtitles.count` 语义为字幕条数（非单元数）。T-025 完成后，`readability.over_limit_cues` 必须为空；残余超限记 warning 的旧软门槛作废。

### 5.10 字幕密度与显示时长硬门（T-025）

- **状态：DONE（Lead 最终确认）**。Compress 已在写最终 SRT 前执行硬门，成功审计、失败审计、CLI 与 Runner 失败语义均按本节验收。实现仅 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`，正式测试仅 `tests/`。
- **适用范围**：Compress 写出的最终 `zh.srt` 与 `bilingual.srt` 分别独立过门；同一条双语 cue 的英文在上、中文在下，英语与中文各占各自文本块，共享同一 start/end。
- **硬阈值**：英文每个非空文本行≤**42** 字符，中文每个非空文本行≤**20** 字符；英文、中文各≤**2** 行；每条 cue 的 `end-start`≥**0.800s**。含边界合格：42/20/2 行/0.800s 通过，43/21/3 行/0.799s 失败。每种语言文本块内不得有空行，cue 必须同时有非空英文与中文；中文 SRT 同样不得出现空 cue。
- **字符口径**：按 Unicode code point 计数（Python `len`），不是字节、显示宽度、字形簇或 UTF-16 单元；空格、标点、数字、英文字母均计入，显式 `\n` 不计入。输入先统一 CRLF/CR 为 LF；不得用 trim、空白折叠、全半角转换、标点删除或 Unicode 归一化绕过计数。组合字符按实际 code point 累计，例如 `e` + U+0301 计 2。
- **时间口径**：以最终 SRT 毫秒时间戳计算整数毫秒差，`800ms` 通过、`799ms` 失败；不用帧数或浮点 epsilon 放宽。每条 sub-cue 必须位于其冻结 unit span 内，首条起点/末条终点与 unit span 一致；同 unit sub-cue 首尾相接、不重叠，跨 unit 不重叠且保持既有顺序/间隙。不得借用相邻 unit 或 unit 外停顿。
- **允许操作**：只在冻结 unit span 内重排显式换行、拆成英中成对 sub-cue、调整 sub-cue 显示时间。除作为断行/切分边界的空白外，不得改 `text_en/text_zh` 的非空白字符序列、顺序、标点或大小写；英文不得拆词，中文不得拆连续 ASCII 词。拼接校验须证明每个 unit 的原文序列在拆分/折行后不重、不丢、不改。
- **配对与语义**：切点优先落在英中对应的句读/语义边界，不得为凑条数跨句重排或把不同句义硬配。同一 unit 的 sub-cue 数中英一致、逐条同序同时间；双语 SRT 与中文 SRT 的 cue 数、顺序、unit 归属和起止时间一致。禁止叠字、截字、缩字、改述、省略或以 `.../…` 代替被删内容；不得把超限内容静默保留在 SRT、烧录层或“成功”产物中。
- **不可变量**：T-025 只改显示层；配音音频采样/内容、`compress_map` 的映射与 unit span、最终 WAV/无声片/成片总时长均不得改变。`compress_map.json` 可追加硬门审计，但既有 `map.segments/map.units/durations` 的时间值不得变化。
- **配置**：阈值置于 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`，键为 `en_line_chars: 42`、`zh_line_chars: 20`、`max_lines: 2`、`min_duration_seconds: 0.8`；缺键、类型错误或值放宽均受控失败，不得回退软门槛。
- **成功审计**：原子写 `compress_map.json`，在 `checks.subtitles` 保留既有字段并新增 `hard_gate`：`status/counting/rules/violations/paired/order_preserved/text_preserved/unit_spans_preserved/audio_unchanged/map_unchanged/total_duration_unchanged`；`violations=[]`、`over_limit_cues=[]`，逐 cue 记录 `unit_id/sub_cue_index/start/end/duration_ms/en_lines/zh_lines/en_line_lengths/zh_line_lengths`。
- **失败审计**：在抛错前原子写 `subtitle_gate_failure.json`，含 `schema_version:1/status:"failed"/stage:"compress"/error/inputs/rules/frozen_units/candidate_cues/violations/invariants`；`inputs` 保留 manifest/VAD/音频/视频路径与 SHA-256，`frozen_units` 保留 unit span 与原始英中文本，`candidate_cues` 保留失败候选，`violations` 逐项给出 unit、cue、语言、实测值/上限/原因。文件保留在 Compress 作业目录，不登记为可下载产物。
- **失败语义**：无法在现有时间轴同时满足时抛 `CompressError`；stderr 首行固定 `SUBTITLE_GATE_FAILED`，中间写 JSON violations，末行重复 `SUBTITLE_GATE_FAILED audit=<绝对路径>`，确保 Runner 截取 stderr 尾部仍保留标记与路径。CLI 返回非 0，Runner 必须落 `status=failed/stage=compress/error.code=compress_failed`，message 保留标记和审计路径，且不发布中/双语 SRT、WAV 或成片。禁止 warning 后成功、截字/缩字、借用 unit 外时间、改音频/压缩图或伪造空 violations。
- **上游单元时长职责〔2026-11-30 T-031 增补；DONE 不重开原段落语义〕**：本门不做补齐，也不为超限上游兜底。上游 TTS 必须保证每个完整语义单元的 `natural_duration` ≥ `stage3_compress.subtitle_gate.min_duration_seconds`（当前 0.8s，即 800ms）；不足者由 T-031 在 TTS 单元尾部补低电平/淡化静音至下限（见 §5.13），不得由本门拉伸 unit span、借相邻 unit 时间或截字。本门阈值（42/20/2/0.800s）与既有 limits/unicode、配对、失败语义、799ms 失败/800ms 通过边界均不变。

### 5.11 TTS 峰值重试保守策略（T-026）

- **状态：DONE（2026-11-29 Lead 最终 PASS）**。只调整峰值重试触发与预算，不重开 T-008 的自然 TTS、manifest/VAD、停顿或卸载契约；verify 正式验收、新 Runner 真实 smoke 与 Lead 本次音频试听均已通过。
- **配置**：`pipeline/config.yaml` 的 `stage2_dub.peak_fix_threshold` 由 **0.85 → 0.95**，`peak_fix_retries` 由 **2 → 1**；`peak_target=0.7` 不变。三个值继续由 `pipeline/subtitle_to_audio.py` 从 `stage2_dub` 读取，不新增 CLI 参数、代码内默认值或第二份配置。
- **触发边界**：对每个完整语义单元的初次及重试合成 take，在单元内后处理与全片归一之前计算绝对峰值。当前生产配置下 **peak≤0.95（含 0.95）不重试；peak>0.95 重试恰好 1 次**。初次合成不计入 retries；每单元总合成次数最多 **2**，`peak_fix_attempts∈{0,1}`，`peak_trace` 长度分别为 1 或 2。
- **最低峰值 take**：逐次比较原始 take 峰值，只保留最低者；重试峰值更低则替换，更高则保留先前 take，并列保留先合成者。一次重试后无论是否仍 >0.95 都立即停止；仍超限时保留最低 take 并进入全片归一，不得追加重试、截峰、截断、丢句或因此判失败。
- **全片统一归一**：完整单元、既有单元间/单元内停顿及安全拼接完成后，对拼接主音频只做一次峰值归一，目标 **0.7**，全片共用一个 gain。禁止逐单元/逐 take 归一、把 0.7 当重试阈值、改变采样数/自然时长或复用旧 SRT。`decisions.config/peaks/units/peak_trace` 继续记录实际配置、归一前后峰值、gain、每单元重试次数与 take 峰值序列，不新增生产入口。
- **配置校验**：缺文件/缺 `stage2_dub`/缺三个 peak 键，或阈值/目标为布尔、字符串、非有限值、非 `(0,1]`，或 `peak_target>peak_fix_threshold`，或 retries 为布尔、非整数、负数，均在模型加载前受控失败（`ValueError`）；不得回退 0.85/2/0.7 或静默截断/强转非法值。当前冻结生产值必须为 0.95/1/0.7。
- **实现边界**：pipeline 只可改 `pipeline/config.yaml` 的 `stage2_dub.peak_fix_threshold/peak_fix_retries`（含对应注释）与 `pipeline/subtitle_to_audio.py` 的必要读取/校验；既有最低 take 选择、全片一次归一及审计语义不改。正式测试由 verify 在 `tests/` 补，pipeline 禁写测试。
- **不变量**：完整语义单元自然中文 TTS、Stage1 唯一改写 owner、不改文本、禁截断/C/A/B/超槽回退、manifest/`vad_intervals.json`、两层停顿与 T-022 安全拼接、Compress/Render 时间轴、8GB GPU 模型串行、VAD/TTS 正常与异常路径显式卸载均不变。
- **收口门（已满足）**：verify 的无回归自动验收、使用新 Runner/真实模型/新产物的真实 smoke 均通过，且 Lead 实际试听本次真实 smoke 音频并确认 PASS（“音频通过”），已于 2026-11-29 改 DONE。
- **收口证据**：全量 **758 passed / 30 skipped**（skip 不计通过）；新 Runner 真实 run `tests/.real_t007/20261129T081521-26566978`，job `20261129161522-aa4bc421`；最终峰值约 **0.7**、重试 **0**，GPU allocated **3482353152→25559040**。本次样片未触发 >0.95，边界由自动测试覆盖。API unittest 因环境缺 `httpx` 记 **INCONCLUSIVE**，未改环境或 lock；完整记录见 `docs/tasks/T-026-tts-peak-retry-policy.md`。

### 5.12 完整语义单元翻译（T-027）

- **状态：DONE（2026-11-29 Lead 最终 PASS，确认“翻译通过了”）**。只改翻译语义单元构建、LLM 输入输出、确定性回映射与失败接线；不重开 Stage1、TTS、Compress、Render。
- **单元构造**：以既有词级对齐 token 序列和源 cue 为唯一源序。每单元至少含 `unit_id`、`word_span`、`source_cue_ids`、完整 `en_text`；`word_span` 使用记录在审计中的半开区间。单元按源序连续、互不重叠，token 并集完整覆盖源 token；每个源 cue 只能归属一个单元，不得跨单元重复或遗漏，也不得为适配预算切开完整单元。`en_text` 必须保留该单元全部源文本，数字、术语和限定条件不得在构造阶段丢失。
- **LLM 契约**：一个完整单元作为一个请求单元进出 LLM；输入携带稳定 `unit_id` 和完整 `en_text`，输出必须按 `unit_id` 精确返回一个非空 `zh_text`。漏单元、多单元、重复 ID、空译文、截断响应或 ID 集合不一致均为错误。上下文锚不得替代单元正文，也不得把邻单元文本并入本单元。
- **确定性回映射**：译后使用源 token/cue 边界及确定性锚把 `zh_text` 回映射为源 cue 的有序中文片段；映射必须单调、完整、无重叠、无空隙，源 token 与目标片段各自恰好覆盖一次。禁止让 LLM 自报 token 对齐，禁止 fuzzy 匹配、逐 cue 补译或按空结果静默保留英文。无法唯一、完整映射时受控失败。
- **数字/术语硬门**：数字按语义值、出现顺序与次数核对，格式化差异只能走同一确定性归一规则；术语沿用 glossary 的 `translate/keep` 策略，`translate` 必须出现规定译名，`keep` 必须保留规定英文。跨 cue 命中在单元层校验后再确定性归属；缺失、重复、冲突或未知策略均拒绝，不得降级为 warning。
- **预算与重试**：调用前检查既有 `llm.max_prompt_tokens`，调用后检查 `llm.num_predict_translate` 与既有字幕行数/字数/CPS 预算。只允许对同一完整单元执行 `translate.compress_max_retries` 内的整体重试；最终仍缺译、超预算或不可映射时失败，不得拆单元、逐 cue 补救、硬截断、写空串缓存后继续或输出英文-only 成功。
- **失败与审计**：原子保留单元清单、源 token 覆盖、原始响应、回映射、违规项和重试次数；Runner 落 `status=failed/stage=stage1/error.code=translation_failed`，不进入 TTS，不发布新的双语 SRT。旧 cue 粒度缓存不得静默当作 T-027 有效结果，必须重新验证或迁移。
- **验证（已通过）**：verify 覆盖 smoke30 第 6–8 条、长句、输入/输出超限、缺译、数字/术语硬门、不可映射和整体重试；真实新产物证明跨 cue 语义单元不再错位，且 Stage1/TTS/Compress/Render 无回归。
- **收口证据**：2026-11-29 Lead 最终 PASS 并确认“翻译通过了”。全量 **830 passed / 30 skipped（skip 不计通过）/ 6 subtests passed**；新真实 run `tests/.real_t007/20261129T102359-522fd82f`，job `20261129182400-13569d2e`；smoke30 第 **6–8 条完整语义、数字、YouTube 归属正确**，**六阶段、四产物齐全**。T-028/T-029 保持 TODO。
- **数字硬门与锚顺序〔2026-11-30 T-030 增补；DONE 不重开原段落语义〕**：数字门由“按序序列匹配”改为**多重集匹配**——对单元源 `numeric_occurrences` 与译文的规范化数字，只比较 `(value, count)` 集合相等；不得再因源/译数字出现顺序不同判失败，原 `number_sequence` 顺序违规作废。术语硬门（`translate/keep` 译名/保留英文与次数）与字面锚（ascii 大写专有名词的全词匹配与次数）保持严格；源序与回映射单调性由**术语锚 + 字面锚的源序约束 + 源 cue/token 边界投影**保证。数字位置锚仅作确定性提示：同 `value` 的第 k 次源出现对第 k 次目标出现，不得因数字锚单独触发“目标锚点顺序与源序冲突”或重叠违规；冲突时以术语/字面锚与边界投影为准，仍禁止 per-cue 回退或模糊匹配。整句单元进出 LLM、`translate.compress_max_retries` 有限重试、失败码与审计不变；不 bump `SEMANTIC_SCHEMA_VERSION`；`numeric_occurrences` 不计入 `contract_fingerprint` 的现状保留。

### 5.13 上游 TTS 单元时长下限（T-031）

- **状态：TODO（Lead 已批准）**。只补 TTS 单元自然音频下限，不改字幕门、不改压缩时间轴、不改文本。
- **唯一配置来源**：下限复用 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate.min_duration_seconds`（当前 `0.8`），由 `pipeline/subtitle_to_audio.py` 只读；禁止新增 `stage2_dub.min_unit_duration_seconds` 或任何第二份 0.8 常量；缺键/类型错误/非有限/≤0 时受控失败，不回退硬编码默认。
- **补足规则**：仅当某完整语义单元自然合成音频时长 `< min_duration_seconds` 时，在该单元 clip 尾部追加低电平/淡化静音（含短淡入淡出，电平沿用既有安全拼接的低电平底噪口径），使单元自然时长达到下限；补足**计入** `natural_duration`、`natural_samples` 与 manifest 的自然起止，后续停顿/归一/拼接基于补足后音频。
- **禁止**：禁止硬零静音、禁止时间拉伸/压缩、禁止截断、禁止改 `text_zh/text_en` 或改写文本、禁止拆单元/合并单元、禁止改字幕门阈值、禁止借压缩或 Render 兜底；不得把补足写成静音段之外的独立单元。
- **不变量**：T-025 门与既有 799/800ms 边界测试、两层停顿 clamp、T-022 安全拼接、T-026 峰值 0.95/1/0.7、manifest/VAD、`vad_intervals.json`、带来源 cue 的英文汇集、Stage1 唯一改写 owner、8GB GPU 串行与 VAD/TTS 显式卸载均不变。

## 6. Render 烧录契约

- Render 仅按压缩图 mux 无声压缩片、最终 WAV 与已通过 T-025 硬门的 retimed 双语字幕，不再变速、裁切、补停顿或静音补足。
- 使用 subtitles 滤镜将双语字幕直接烧录到画面，英文在上、中文在下；推翻 `mov_text` 方案。
- 视频：x264，CRF20，preset medium；保持源分辨率和源帧率。
- 音频：AAC，48kHz，192kbps；禁止 `apad` 和 `-shortest`，禁止截断。
- 输出前保留最终 WAV、retimed SRT 与连续压缩图；合成失败不得删除审计产物。
- 最终 WAV 必须已满足 §5.6 intra 后处理安全约束；Render 不得重新引入硬零拼接、语音中停顿或无淡化静音拼接。
- **新时长不变量**：成片视频、成片音频、容器三时长一致且等于压缩图终点，最终 WAV 也与之一致；两两差≤1 输出帧（25fps 时 1 帧=0.04s），不再比较源时长（成片故意比源短）。对输出抽帧并确认可见双语字幕。

## 7. 字段级 API 规范

统一错误体为 `{code:string,message:string}`；语义错误使用 400、404、409、507。所有路径冻结如下。

### 7.1 创建任务

`POST /api/jobs`

- 请求：`multipart/form-data`；`video: File` 必填，仅 `.mp4`；`voice_id: string` 可选，默认 `voice_odette`。
- 上传上限 **1 GiB = 1073741824 字节**（Lead 定值）：按声明 Content-Length 与实际接收字节双重校验，超限返回 **400** `upload_too_large`。
- 先在保存文件前检查可用磁盘，不足返回 **507**，不创建可执行任务。
- 成功：**202**，`{id:string,status:"queued"}`。
- 缺少/非 `.mp4`/非法视频或音色参数：**400**。

### 7.2 查询任务

`GET /api/jobs/{id}` → **200**：

```json
{
  "id": "job-id",
  "status": "queued|running|cancelling|succeeded|failed|cancelled",
  "stage": null,
  "percent": 0,
  "error": null,
  "artifacts": [{"kind":"video","url":"/api/jobs/job-id/artifacts/video"}]
}
```

`stage` 为 null 或 `asr/survey/stage1/tts/compress/render`；`percent` 为 0–100；失败时 `error` 为 `{code,message}`；`artifacts` 的 kind 仅 `video/bilingual_srt/zh_srt/wav`，仅列出已完整落盘产物。任务不存在返回 404。

### 7.3 取消任务

`POST /api/jobs/{id}/cancel` → **200** `{status:string}`，返回当前任务状态。创建 `cancel.flag`，并终止运行中的子进程树；完成后状态必须为 `cancelled`。任务不存在 404；已处终态且不可取消返回 409。
**〔2026-11-30 T-032 增补；DONE 不重开原段落语义〕取消恢复与启动 reconcile**：
- 状态枚举保持冻结 6 值 `queued/running/cancelling/succeeded/failed/cancelled`，**不新增 `interrupted`**；`cancelling` 允许跨进程重启持久存在，但必须可被启动 reconcile 收敛。
- 应用启动（Runner 启动、接受请求之前）扫描 `resource/jobs/` 中状态为 `cancelling` 的任务，逐个判定是否仍有活动执行者。判定**不得只看 PID**：必须同时核实该 PID 的命令行包含该任务/runner 标记（任务 ID、作业目录或 runner 标记）且进程启动时间晚于任务创建、早于当前，属合理区间；任一不满足即视为不活跃（含 PID 已被无关进程复用）。
- 真活跃：保持 `cancelling`，不杀进程、不发新 `cancel.flag` 以外的副作用；`DELETE` 继续 409 `job_not_deletable`。
- 不活跃：把该任务落 `cancelled`（`error` 为 null 或保留既有取消错误），追加一条 `events.jsonl` 终态事件；不删除目录、不改 `artifacts`、不清理 `work/` 中间产物。
- reconcile 只写 `job.json` 与 `events.jsonl`；不得启动、恢复或重跑任务；`queued/running` 孤儿不在本规则自动改写范围，需另行批准。

### 7.4 音色

`GET /api/voices` → **200**：

```json
{
  "default_voice_id": "voice_odette",
  "voices": [{"id":"voice_odette","name":"Odette","default":true,"kind":"builtin"}]
}
```

每项字段固定为 `id:string,name:string,default:boolean,kind:string`；`kind` 仅 `builtin|uploaded`（Lead 批准新增字段）。列表合并内置（`server/tts/voice_*`）与上传（`resource/voices/`）音色；默认项恒为 `voice_odette`。

`POST /api/voices`（Lead 批准默认值全批）

- 请求：`multipart/form-data`；`audio: File` 必填，仅 `.wav`，上限 **20 MiB = 20971520 字节**，时长 **3–30s**；`text: string` 必填（参考文本，≤**500** 字）；`name: string` 必填（≤**40** 字）。
- 保存前磁盘预检，不足 **507**；扩展名/大小/时长/文本/名称任一不合规 **400**；名称或 id 冲突 **409**。
- 成功：**201**，返回新建项 `{id,name,default:false,kind:"uploaded"}`；落盘 `resource/voices/{id}/{prompt.wav,prompt.lab,voice.json}`（原子落盘）。

`DELETE /api/voices/{id}`

- 仅 `kind:"uploaded"` 可删；成功 **200** `{id,deleted:true}`，移除对应目录，不得级联删除任务。
- 被 `queued/running/cancelling` 任务引用的上传音色拒删 **409** `voice_in_use`，音色目录保留（实现证据 `server/api/voices.py:332-339`，占用状态判定见 `:350-363`）。
- 内置音色拒删 **409** `voice_not_deletable`；不存在 **404**；其余删除约束不变。

Runner 接线：上传音色任务由 Runner 传 `--prompt-wav resource/voices/{id}/prompt.wav`（`prompt.lab` 同目录，入口自读），内置音色维持现有 `--voice` 路径；`pipeline/` 零改动（T-014）。`POST /api/jobs` 的 `voice_id` 须为已知音色（内置或上传），否则 400。

### 7.5 任务事件

`GET /api/jobs/{id}/events`

- 响应 `text/event-stream`，无需长任务轮询。
- 每个事件携带递增 `id: {seq}`，`data:` 为与 `GET /api/jobs/{id}` 完全相同的 JSON payload。
- 事件来源为 `events.jsonl`，成功、失败、取消终态均发送最终 payload。T-003 的 API/SSE payload 结构不变，仅 `stage` 枚举增加 `compress`。
- **全量回放（刷新恢复契约）**：新建连接（无 `Last-Event-ID`）从 `events.jsonl` 首条起全量回放既有事件，再续接实时事件；终态 payload 发送后结束流。前端刷新恢复即依赖该回放（见 §8.1），后端不得只推送增量导致刷新后进度丢失。

### 7.6 产物文件

`GET /api/jobs/{id}/artifacts/{kind}?disposition=inline|attachment`

- `kind` 仅 `video|bilingual_srt|zh_srt|wav`；`disposition` 缺省 `inline`。
- 支持 HTTP `Range`，有效分段返回 206；attachment 设置下载响应头。
- 任务/产物不存在 404，非法 kind/disposition 400，产物未就绪或状态冲突 409。

### 7.7 历史任务

`GET /api/jobs` → **200** `{jobs: [...]}`：数组元素与 §7.2 单任务 payload 同构，按 `id` 降序（最新在前）；无任务时为空数组。不引入数据库，来源为 `resource/jobs/` 目录扫描 + 内存队列状态。

`DELETE /api/jobs/{id}`

- 仅终态 `succeeded/failed/cancelled` 可删；成功 **200** `{id,deleted:true}`，移除整个 `resource/jobs/{id}/` 目录并同步内存状态。
- **`queued/running/cancelling` 均拒删 409 `job_not_deletable`**（Lead 批准，冻结码）；不存在 **404**。
- **〔2026-11-30 T-032 增补；DONE 不重开原段落语义〕**`cancelling` 的唯一删除例外：先执行与 §7.3 相同的“是否仍活跃”判定（命令行含任务/runner 标记且启动时间合理，不看 PID 单值）；确认无活动 runner/子进程后，可将该任务落 `cancelled` 并按终态删除，成功 200。判定为真活跃时仍 409 `job_not_deletable`，且不得杀进程。`queued/running` 无论是否活跃均保持 409。删除仍不得级联任务或音色。
- 删除是“产物永久保留至用户自删”的自删入口；不得级联删除其他任务或音色。

## 8. 前端设计与视觉契约

### 8.1 视图、组件与交互流

三个视图职责冻结，均须有独立可刷新 URL/深链接，并由浏览器前进/后退恢复：

- **工作台**：创建任务，承载上传、音色选择/管理与提交；创建成功进入任务详情。上传框不得固定 `208px`，选文件后收缩；顶部说明与导航去重；手机导航持久可见。
- **任务库**：历史任务列表同时呈现状态、阶段与百分比；点击任务进入详情；仅终态可删除，删除当前详情任务后回任务库。减少面板嵌套，提高 ID/时间可读性，删除键保持次要视觉层级。
- **任务详情**：单任务进度、SSE 恢复、取消、双语字幕/视频预览与四类产物下载。媒体预览区常驻可见，进度轨不得挤压视频；百分比可仅由进度条宽度与 ARIA 表达，不强制可见数字；状态、百分比数字、六阶段与横幅不得重复表达；产物使用紧凑单行/双列容器。

组件按视图归属：

- `UploadPanel`：选择/拖入本地视频，展示文件信息与磁盘/校验错误；空态上传框与选文件后的紧凑态使用不同高度。
- `VoiceSelect` / `VoiceManager`：加载音色（含 `kind` 区分内置/上传），默认 Odette；上传参考音频（前端先校验 .wav/20MiB/文本≤500/名称≤40，超限不发请求；时长 3–30s 以服务端校验为准），删除仅限上传音色且需确认，内置不可删。
- `JobHistory`：历史任务列表（状态/阶段/百分比），点击恢复查看；删除仅终态可用，非终态明确提示 409 `job_not_deletable`。
- `JobProgress`：建立 SSE，显示六阶段、状态、失败错误，包含 `compress` 阶段展示；提供取消及取消中状态。百分比可仅用于进度条宽度及 `progressbar` ARIA 值/文本，不强制额外可见数字；保留阶段轨与无障碍语义，不得与页面标题、阶段轨或横幅重复堆叠同一进度信息。
- **刷新恢复**：创建任务成功时写 localStorage 键 **`studyhack.last_job_id`**（键名冻结）；进入或刷新任务详情时若该键存在，`GET /api/jobs/{id}` 后对非终态任务建立 SSE 全量回放恢复进度；任务终态或删除后清除该键；任务已不存在（404）时清除并回落到工作台上传态。详情深链接须能恢复同一任务，前进/后退须恢复对应视图与任务；页面壳不得产生第二个长滚动，长内容由局部容器承担。
- `SubtitlePreview`：预览双语 SRT，展示英上中下顺序；长字幕使用独立限高 `clamp(240px, 48dvh, 560px)` 滚动区，字幕数量不得撑长区外页面。支持全文搜索、命中与当前 cue 双重高亮、点击 cue 定位媒体；用户滚动暂停自动跟随，提供“回当前”恢复；区域内支持 ↑↓ 切换 cue、Enter 定位、`/` 聚焦搜索、Esc 退出搜索/键盘模式；刷新恢复 query、当前 cue 与 follow 状态。桌面端字幕与媒体双栏常驻，移动端点击定位后可见媒体；英中层级、时间栏宽度与每屏信息密度由 T-020 重做。本期不虚拟化，5000 cue 为性能闸门。
- `VideoPreview`：预览烧录成片，媒体预览区在任务详情常驻可见；真实端与 demo 本地样片分别归属独立壳。
- `ArtifactDownloads`：成片、双语 SRT、中文 SRT、WAV 下载；使用紧凑单行/双列容器，不无限下叠。
- `ErrorState` / `CancelButton`：覆盖上传失败、运行失败、取消、终态和 SSE 异常提示。

主流程为“工作台创建 → 任务详情 SSE 进度 → 双语 SRT/烧录片预览 → 下载”；历史任务经任务库进入详情。失败保留可重试入口与错误详情；取消需确认并反映真实终态，不能用前端假象代替取消结果。

### 8.2 api/demo 隔离

真实端生产客户端位于 `web/src/api/`；demo 独立站位于 `web/demo/`，使用独立 HTML 壳、独立入口、内置只读 job 与本地样片。demo 不得复用生产 client 或生产壳，不上传、不启动真实任务、不写生产事件，不请求任何 API；无运行时开关，backend 零配合。真实端不得出现 demo 入口。

T-024 采用同包双入口与 `/demo/` 独立路由，一次 `npm run build` 同时产出真实 `dist/` 和静态 `dist/demo/`；demo 的脚本、样式与样片均使用相对资源，可由静态文件服务直接打开。不得为 demo 增加后端、代理或单独运行时。

### 8.3 视觉要点

废止原“单页一步接一步工作区”，以工作台/任务库/任务详情三视图划分信息职责。废除“卡片堆叠/单页长滚动”作为验收口径，改为验收**单一滚动 owner、媒体优先、紧凑产物与层级去重**：页面壳不产生第二个长滚动，长字幕、长列表等由局部容器承担；任务详情媒体预览常驻，进度轨不挤压视频；产物紧凑排列，状态/阶段/横幅不重复表达，百分比可仅由进度条宽度与 ARIA 表达且不强制可见数字。工作台聚焦创建，任务库聚焦查找与次要删除操作，详情聚焦单任务进度、预览和下载。失败、取消中、已取消和成功必须有可区分且文字可读的样式；长文件名、长错误和窄屏不得破坏布局。design-review 以本节与上述视图/组件/状态完整性为准。

### 8.4 布局骨架与视觉重做（T-020，Lead 指令）

- T-023 长字幕功能、T-024 独立静态 demo 与 T-020 布局骨架/视觉重做均为 DONE；依赖保持 **T-023 → T-024 → T-020**。本轮是布局骨架与视觉重做，不是小修小补。
- **T-020 收口**：独立 reviewer **PASS**。真实 production 证据为 `web/screenshots/t020-bottom-balance/production/1440x1000.png` 与 `390x844.png`（仓库根 `D:\you-can-do-it`），验证桌面共同顶边/底边平衡、移动端单栏；当前实现为 `web/src/styles.css:518` 下载区 `align-self: end`。demo 截图不作为 production 证据；正式自动回归仍由 T-019 执行。
- 布局骨架与滚动 owner 明确属于 T-020 呈现层：允许重排 JSX/CSS、去外层卡、调整状态密度、响应式导航、单一滚动 owner、字幕双栏与双重高亮；不得改路由、状态机或业务逻辑。
- 参考仓库为 `workspace/reference/YouDub-Desktop/apps/web/src`。仅借鉴限宽与组距、窄栏折叠、媒体优先、产物紧凑、步骤后置、字幕与媒体常驻；必须提交 reference mapping。禁止照搬 Hero、渐变、视觉 token、文案、桌面标题栏、多导航、封面分页、画布、代码或具体卡片外观。
- 保留现有配色、字体、风格与视觉令牌，保留全部冻结功能、长字幕交互与 api/demo 隔离；不改变功能契约、API、数据流、SSE、localStorage、路由、状态机或依赖，不扩展视图。
- frontend 使用已安装的 **frontend-design** 与 **Impeccable**（/polish /audit /critique /typeset /animate）自查，并留存参考映射、真实 Chrome 截图迭代记录及双技能自查记录；记录放提交说明或 PR 描述，不写 `docs/`。
- architect 已按本轮 Lead 指令同步 §8；T-020 不写 `docs/`。design-review 按更新后的 §8 与 T-020 任务卡验收。

## 9. 失败处理

- 磁盘不足在接收前返回 507；非法输入 400，不存在资源 404，状态冲突 409。
- 阶段采用原子落盘与幂等重试；失败保留完整产物和错误，不将半成品登记为可下载。
- Ollama/模型缺失在对应前置检查明确失败；FFmpeg/FFprobe 只做存在性检查。
- 自然 TTS、Compress 或 Render 失败应明确落盘；不得用塞槽、超槽回退、截断、无上限拉伸、`apad` 或保源时长校验伪装成功。
- T-026 peak 配置缺键/非法值按 §5.11 在加载模型前受控失败，不回落旧默认；按当前 0.95/1 策略重试后仍超阈值不属于失败，保留最低 take 后继续全片归一。
- T-025 字幕硬门失败按 §5.10：`CompressError` + stderr `SUBTITLE_GATE_FAILED` + `subtitle_gate_failure.json`；Runner 落 `compress_failed`，message 保留审计路径。不得发布超限 SRT 或把失败降级为 warning。
- T-027 翻译失败按 §5.12 落 `stage1/translation_failed`，保留完整单元与映射审计，不进入 TTS；不得逐 cue 补救或发布部分成功。
- T-028 sidecar 启动失败、令牌校验失败或退出清理失败都必须可见且非零退出；不得退回无令牌公网端口或遗留子进程。
- T-029 硬件不支持、镜像/校验失败、磁盘不足或 manifest revision 不匹配均受控失败；不得静默使用 CPU、未校验文件或改写活跃 runtime。
- **〔2026-12-02 T-038～T-044 增补〕安装态失败处理**：ACL 未生效导致标准用户无法写 `runtime/models` 时，③ 必须报具体路径与“仅 runtime/models 可写”，不得提示“以管理员运行”绕过；对只读区写入失败统一 `install_dir_readonly`；constraint 文件缺失 `runtime_constraint_missing`，禁止无 constraint 继续安装；pip 失败诊断必须保留包名与错误类型（头尾保留，不得只留 400 字符尾部），③ 文案固定“该步骤需要修复安装环境/安装包后才能继续”，不得把失败表述为可直接重试成功；安装态忽略 env 覆盖属正常语义但必须可见记录，不得静默。
- 取消写标志并终止 Windows 进程树，最终状态落盘；永久产物仅用户自删。
- **〔2026-11-30 T-032 增补；DONE 不重开原段落语义〕取消恢复失败处理**：启动 reconcile 无法读取某任务 `job.json` 时跳过并告警，不改写该目录；判定活跃所需的进程查询失败时保守视为“可能活跃”，保持 `cancelling` 并 409，不落 `cancelled`、不杀进程；不得以“PID 存在”单独作为活跃证据（防 PID 复用误判），也不得以“PID 不存在”为由跳过命令行与启动时间校验。reconcile 自身异常必须可见（日志/告警），不得静默吞掉导致任务永久 `cancelling`。

## 10. 测试策略

- verify 独占 `tests/`；ASR 文本单测之外，必须补 Stage0/1、自然 TTS、Compress、VAD/模型生命周期、Runner、API、Render 和前端契约测试。
- **T-027（DONE，Lead 最终 PASS）**：verify 已覆盖完整单元字段与 token/cue 精确覆盖、跨 cue 长句、smoke30 第 6–8 条、输入/输出超限、缺译、数字/术语硬门、不可映射、同单元有限重试及 Runner `stage1/translation_failed`；真实 smoke 已生成新翻译产物并回归 Stage1/TTS/Compress/Render。最终证据：全量 **830 passed / 30 skipped（skip 不计通过）/ 6 subtests passed**；新真实 run `tests/.real_t007/20261129T102359-522fd82f`，job `20261129182400-13569d2e`；smoke30 第 **6–8 条完整语义、数字、YouTube 归属正确**，**六阶段、四产物齐全**。Lead 确认“翻译通过了”。
- **T-028（TODO）**：verify 覆盖 Electron 构建/启动、随机 loopback 端口与令牌、`/api/health`、同源静态页、SSE/Range/1 GiB 上传、正常/异常退出进程树清理、每用户安装与可选数据目录；桌面 smoke 不得以浏览器 dev server 替代。
- **T-030（TODO）**：verify 覆盖数字同值不同序通过、缺值/多值/次数不符失败、同值多次配对、术语与字面锚顺序冲突仍失败、数字锚乱序不单独失败、无 per-cue 回退；断言 `SEMANTIC_SCHEMA_VERSION` 与 `contract_fingerprint` 行为不变。
- **T-031（TODO）**：verify 覆盖单元自然时长 <0.8s 补至 ≥0.8s、≥0.8s 不补、补足计入 `natural_duration`/`natural_samples`、尾部为低电平/淡化而非硬零、无拉伸/截断/文本改动、下限读取 `stage3_compress.subtitle_gate.min_duration_seconds` 而非第二份键；断言 T-025 门既有 799/800ms 与 limits 回归不变。
- **T-032（TODO）**：verify 覆盖启动 reconcile：真活跃（命令行含任务/runner 标记且启动时间合理）保持 `cancelling` 且 409、不杀进程；PID 被复用/命令行不含标记/启动时间不合理判不活跃落 `cancelled`；reconcile 只改 `job.json`/`events.jsonl`，目录与产物字节不变；确认无活动进程后 `cancelling` 可删，`queued/running` 仍 409；状态枚举仍为 6 值。- **T-029（TODO）**：verify 覆盖无 uv 干净 Windows 安装、只读安装目录、用户数据分层、内嵌 Python/venv/pip、固定 requirements/wheelhouse、NVIDIA 8GB CUDA 选轮与不支持硬件失败、manifest revision/大小/SHA256、镜像故障转移、`.part` 续传、按工作流模型下载及旧 uv 路径/venv 不变；新路径真实 smoke 通过后才允许默认迁移。
- TTS 测试验证完整单元自然合成、manifest/英文汇集、`vad_intervals.json`、禁止截断/旧 SRT、峰值 0.7 和卸载/清缓存，不再验收 C/A/B 或超槽回退。
- **T-026（POST-P2，DONE）**：verify 在 `tests/` 覆盖 0.95 等值不重试、刚高于 0.95 恰好重试 1 次、每单元总合成≤2、`attempts∈{0,1}`、低/高/并列 take 选择、重试后仍超限即停止、全片一次归一 0.7 与 gain 共用、peak 配置非法值受控失败；回归完整单元/manifest/VAD/两层停顿与安全拼接/Compress/Render/8GB GPU 串行及 VAD/TTS 显式卸载。最终全量 **758 passed / 30 skipped**；新 Runner 真实 run `tests/.real_t007/20261129T081521-26566978`（job `20261129161522-aa4bc421`）最终峰值约 0.7、重试 0、GPU allocated 3482353152→25559040，Lead 试听 PASS。样片未触发 >0.95，边界由自动测试覆盖；API unittest 缺 `httpx` 的环境结果保留为 INCONCLUSIVE。正式自动验收未由 pipeline 写测试；详见 `docs/tasks/T-026-tts-peak-retry-policy.md`。
- verify 新增 `tests/pipeline/test_compression_map.py`、`tests/pipeline/test_compression_media.py`；断言压缩映射连续、语音/非语音运动限速≤1.2x、仅极长空白裁切、无 CUDA、最终时间轴一致（成片视频/音频/容器/最终 WAV/压缩图终点两两差≤1 输出帧）。实现 agent 禁写 `tests/`。
- **T-025（POST-P2，DONE）**：verify 已在 `tests/pipeline/test_subtitle_density_gate.py` 覆盖 42/43、20/21、2/3 行、800/799ms 边界，Unicode code point/组合字符/空白口径，英中配对与顺序/文本不丢失，冻结 unit span/音频/`compress_map`/总时长不变；覆盖不可满足时 `CompressError`、stderr/CLI/Runner `compress_failed`、失败审计完整且不发布超限 SRT。最终证据：limits/unicode **49 passed**、pairing/invariants **5 passed**、failure/CLI **10 passed**、Runner **1 test OK**、压缩回归 **9 passed**、`tests/web/` **13 passed**、server Runner/API unittest **21 OK**、全量 **695 passed / 30 skipped**；30 秒真实样片 **Compress→Render PASS**。完整命令与收口记录见 `docs/tasks/T-025-subtitle-density-gate.md`。
- Windows 取消验收必须真实终止含子进程/孙进程的进程树，不以 mock 代替。
- 最终使用新 Runner 对真实样片和真实新管线 smoke，禁止复用旧手工产物；执行最终时间轴和抽帧字幕检查，不再比较源时长。
- 测试可用假模型/monkeypatch 做单元覆盖，但 T-007 的真实 smoke 不得用其替代真实链路。
- **T-019 收口（Phase 2，DONE）**：verify 已完成音色 API（POST 校验全批/GET kind/DELETE 内置 409 `voice_not_deletable`、非终态任务占用 409 `voice_in_use`）、历史 API（列表/终态删除/非终态 409 `job_not_deletable`/不存在 404 `job_not_found`/整目录清理及损坏 `job.json`、无 `job.json` 孤儿目录行为与风险记录）、刷新恢复（localStorage 键 + SSE 全量回放）、Runner `--prompt-wav` 接线（该接线卡 `pipeline/` 零改动）测试；**多视图验收**覆盖三视图、任务跳转、深链接、前进/后退、刷新、历史删除后列表移除/清恢复键/回任务库与 SSE 恢复；**长字幕验收**覆盖 5000 cue 不撑长页面、限高独立滚动、全文搜索、命中/当前 cue 高亮、点击定位媒体、用户滚动暂停自动跟随与回当前、区域内 ↑↓/Enter/`/`/Esc、刷新恢复 query/cue/follow；**demo 验收**覆盖同包双入口独立构建、`dist/demo/` 静态直开与相对资源、网络零 API、真实端无 demo 入口；**停顿 clamp 单测**覆盖两层公式边界值：单元间 clamp(源间隙×0.40, 0.30, 1.20)、单元内 clamp(源静音×0.40, 0.15, 1.20)（低于下限/区间内/高于上限）；**音频伪影回归**覆盖硬零拼接、`source_gap=0` 误插入、语音中插入、两侧低能量落点与 5–10ms 淡化/底噪，且不改变最终时长不变量。最终证据与临时双环境口径见 `docs/tasks/T-019-phase2-verify.md`。
- **T-019 视觉与布局验收**：真实 Chrome 在 **1440×1000** 与 **390×844** 复核工作台、任务库、任务详情及 demo 独立站的单一滚动 owner、媒体优先、紧凑产物、层级去重与响应式导航；长字幕验证桌面字幕/媒体双栏常驻、移动端点击定位后媒体可见，并保留限高、搜索/命中/当前双重高亮、跟随/键盘/刷新恢复；demo 独立站按 §8.3–§8.4 做视觉复核且维持零 API。正式测试仍由 verify 在 `tests/` 执行。
- **T-038～T-044（2026-12-02，安装态收口链）**：verify 在 `tests/` 分别覆盖——
  - T-038 `verify_t038_install_acl.ps1`：根 Users `(RX)`、仅 `runtime`/`models` 含 `(M)`；写探针成功/失败；覆盖安装保留哨兵且 ACL 幂等。
  - T-039 `test_t039_bootstrap_paths.py` + `verify_t039_layout.ps1`：`--models-dir` 唯一根、plan `models_root`、模型 `writes="models_root"`、两目录就位且无载荷增长。
  - T-040 `test_t040_path_resolution.py` + `verify_t040_wizard_step1.ps1`：安装态固定根且忽略 env（可见）、开发态 env/legacy、①无运行时选择、旧数据只读提示无删除/迁移、②门禁与 `ok` 不变、四处路径一致。
  - T-041 `verify_t041_brand.ps1` + `test_t041_identifiers.py`：appId/productName/exe 版本信息、`userData`=`%APPDATA%\DubStudio` 且旧 `%APPDATA%\studyHack` 不被读取、通道/bridge/env/存储键零改动、并存不受影响。
  - T-042 `test_t042_write_paths.py` + `verify_t042_uninstall_keep.ps1`：`--constraint` 与 `--cache-dir` 并存、缓存/临时落 runtime/models、`install_dir_readonly`、卸载保留/重装复用。
  - T-043 `verify_t043_end_to_end.ps1` + `test_t043_consistency.py`：串起 ACL→①→②→③→30s smoke→卸载→重装→并存；真实 26G/GPU/成片为 Lead 人工项，未执行标“人工待办”，不得计 PASS。
  - T-044 `test_t044_pip_constraint.py`：constraint 内容与路径、缺失受控失败、`_tail` 保留包名与错误类型、镜像/重试零改动；真实 venv 构建与打包含 constraint 文件为人工/打包断言。
  - 任何卡不得以单点测试代替 T-043 组合门禁，也不得为通过验收改实现代码或环境。

## 11. 桌面安装与资源生命周期

### 11.1 Electron 桌面壳（T-028）

- **状态：TODO（Lead 已批准）**。Electron 主进程、preload、sidecar 管理与打包配置归 `web/desktop/`；backend 只在 `server/` 增加同源托管、健康检查、令牌校验和退出清理接线，pipeline 不改算法。
- **桌面模式与令牌传递**：renderer 加载 `http://127.0.0.1:<ephemeral-port>/`，静态页与 `/api` 同源。Electron 通过环境变量 `STUDYHACK_DESKTOP_TOKEN` 向 sidecar 传入每轮随机令牌；backend 仅在该模式校验，普通 bat/dev 不设置、不要求令牌。令牌不得硬编码、进入 URL/日志/ready 文件/产物或回退为无令牌桌面监听。
- **鉴权入口与覆盖**：桌面模式接受 HttpOnly cookie `studyhack_desktop_token` 或请求头 `X-StudyHack-Token`。除 `GET /api/health` 外，所有 API、SSE/EventSource、静态文件、video 与 download 同源请求均校验令牌；同源 cookie 保证 EventSource 与媒体请求无需把令牌拼入 URL。
- **端口就绪握手**：backend CLI 支持 `--port 0` 与 `--ready-file <temp JSON>`，绑定实际可用端口后原子写 `{"port":实际端口}`。Electron 轮询该临时文件，读取端口后设置 HttpOnly cookie `studyhack_desktop_token`，再加载 `http://127.0.0.1:<port>/`；ready 文件不含令牌。
- **健康与关闭 API**：`GET /api/health` 无需令牌，只返回 **200** `{ "status": "ok" }`，不加载模型、不泄露路径/硬件/密钥。桌面退出使用 `POST /api/shutdown`，必须携带有效令牌，backend 完成清理后返回 **200**。
- **兼容验收**：现有相对 `/api` 客户端继续可用；SSE 全量回放/终态、产物 Range 206/416、attachment/inline、`.mp4` 1 GiB=1073741824 字节上限与 507 磁盘预检在 Electron 内实测。普通 bat/dev 无令牌路径与桌面 cookie/请求头鉴权路径分别验收。
- **进程生命周期**：Electron 正常退出先请求 shutdown 并等待清理/进程结束；超时或请求失败时以 `taskkill /PID <sidecar-pid> /T /F` 兜底。正常关闭、窗口关闭、主进程崩溃、启动失败和 Windows 会话结束均须终止 sidecar 进程树，包含 Runner、ASR/TTS 与 FFmpeg 子进程；backend 清理 Runner 子进程时保持既有 Job Object/进程树边界。清理失败必须可见，不能只杀直接子进程或依赖进程自然退出。
- **安装与数据目录**：首版为 Windows 每用户安装包，不要求管理员权限。**〔2026-12-02 T-038～T-042 修订〕**安装目录中代码与载荷只读，仅 `runtime\` 与 `models\` 对当前用户可写；`runtime`、`models` 并列落安装目录，数据目录只承载 `jobs/`、`voices/` 与 settings。数据目录默认落在当前用户目录，首次启动允许选择其他可写目录；选择需校验存在/可创建/可写、支持空格与 Unicode，并持久化。旧版本的 `%APPDATA%\studyHack\runtime` 与旧数据目录**不迁移、不沿用**，向导①只做只读提示，用户可手动删除；现有任务、音色和产物不得被静默换库或丢失（旧版并存时原目录不动）。
- **首次启动、适配与参考边界**：首版建立首次启动下载/初始化交互；T-029 验证前，旧环境适配器允许显式设置 `STUDYHACK_PROJECT_ROOT` 指向当前源码与现有 venv 所在项目根，安装包不内置这些源码/venv 环境。〔2026-11-30 T-035 增补；不重开原段落 DONE 语义〕该句"源码"部分已被 T-035 覆盖：包内现含 `server/`、`pipeline/` 源码、`web/dist`、瘦 Python（python-build-standalone 3.12.14）与 ffmpeg/ffprobe，venv 仍不内置、由首次引导创建。不得自动迁移、改写或删除现有环境，也不得静默改库、删除 uv 或改写现有 venv。YouDub-Desktop 仅借鉴桌面进程和资源分层，不复制代码、视觉、标题栏、导航或组件外观。

### 11.2 无 uv ResourceManager（T-029）

- **状态：TODO（Lead 已批准）**。ResourceManager、manifest、下载器、硬件探测、运行时安装和默认启动迁移归 backend `server/`；pipeline 仅允许必要路径/配置适配，正式测试归 verify。
- **只读安装目录**：应用代码、Electron、内嵌 Python 分发包、固定 requirements 与 wheelhouse 作为安装载荷保持只读；运行时不得向安装目录写 venv、缓存、日志、模型或任务。**〔2026-12-02 T-038/T-039/T-042 修订；不重开原段落 DONE 语义〕**该句中“不得向安装目录写”收窄为“不得向安装目录的代码/载荷区写”：安装目录下与代码并列的 `runtime\`、`models\` 对当前用户可写，承载 venv、logs、scoped pip 缓存与模型；数据目录只留 jobs/voices/settings。ACL 矩阵与卸载保留见 §2、§11.3。
- **用户数据分层**：在 T-028 选定的数据目录下管理 `runtime/`（base Python、`venvs/asr`、`venvs/tts`、`ffmpeg`）、`models/`（ASR/Aligner/TTS）、`jobs/`、`voices/`、`cache/downloads/`、`logs/`。目录创建、空间预检、并发锁与原子切换均在该根目录内完成。
- **环境构建**：使用内嵌 Python 3.12 创建 ASR/TTS 独立 venv，经 venv 自带 pip 从固定 requirements/wheelhouse 安装〔2026-11-30 T-035 增补；不重开原段落 DONE 语义〕：首装改走镜像在线 pip（清华镜像 + torch 国内镜像探测/回退），wheelhouse 方案是否随包退回 T-029 决定；新路径不得调用 uv。先支持 NVIDIA 8GB/CUDA，依据显卡、驱动与 CUDA 兼容性选择固定 CUDA wheel；不支持时明确失败，不静默切换 CPU。ASR/TTS 仍串行加载并在退出时卸载。
- **Manifest 与下载**：manifest 至少含 `schema_version/revision/platform/files`，每个文件记录相对路径、大小、SHA-256 与用途；安装/升级按 revision 校验后原子激活，不原地改写活跃环境。下载支持有序镜像、HTTP Range、`.part` 临时文件与重启续传；完成前校验声明大小和 SHA-256，失败文件不得标记就绪。
- **模型工作流**：首次启动只初始化 runtime/FFmpeg 等公共依赖；ASR/Aligner 与 TTS 模型按工作流阶段按需下载、校验并解锁，不一次性下载全部模型，也不并行加载 GPU 模型。Ollama 继续外部可用，只检查配置端点/模型并保持 `keep_alive=0`。
- **迁移门**：实现阶段保留 `server/setup_and_start.bat`、uv lock/缓存和现有 `server/asr/.venv`、`server/tts/.venv`，不得删除或改写。verify 在无 uv 的干净 Windows 环境证明新安装、续传、硬件选轮、退出清理和真实 smoke 通过后，才允许把默认启动/安装切到 ResourceManager；旧文件/环境的物理清理须另行批准。

#### 11.2 增补：T-035 安装载荷与运行时布局勘误（2026-11-30）〔2026-11-30 T-035 增补；不重开原段落 DONE 语义〕

> 只替换下面四点；上列 §11.2 其余段落（只读安装目录、manifest/续传、模型按工作流、迁移门）原义不变，不重开 DONE 语义。权威细节见 `docs/tasks/T-035-bundled-runtime-packaging.md`。
> **〔2026-12-02 T-039/T-040/T-042/T-041 取代〕**第 2、3、4 点中的“数据目录 models”“`%APPDATA%\studyHack\runtime`”“模型落 `<数据目录>/models`”“默认数据目录 `~/studyHack`”已失效：runtime 与 models 并列固定 `<安装目录>\{runtime,models}`，环境变量仅开发态生效，卸载保留两目录；`userData` 与默认数据目录改为 `<APPdata|home>\DubStudio`（旧 `studyHack` 不读取、不迁移、可手工删除）；以 §11.3 为准，第 1 点载荷清单与“不含 venv/模型/__pycache__”继续有效。

1. **安装载荷**：壳（Electron，`web/desktop/`）+ `web/dist` + `server/` 纯源码 + `pipeline/` 纯源码 + 瘦 Python（python-build-standalone 3.12.14 x64）+ `ffmpeg/bin/{ffmpeg,ffprobe}.exe` 与 license。**不含** venv、模型、`__pycache__`/`*.pyc`、`tests/` 与夹具、`resource/jobs` 等工作区产物；依赖在首装时从镜像按固定 requirements 安装（wheelhouse 是否随包退回 T-029 决定）。
2. **数据目录分层**：`<数据目录>/models`、`<数据目录>/jobs`、`<数据目录>/voices`（默认 `~/studyHack`〔2026-12-02 T-041 改为 `~\DubStudio`，旧目录不自动接管〕，模板 `<数据目录>/models|jobs|voices`）；`runtime/` 不再放在数据目录内。
3. **运行时根（固定 `userData`）**：`%APPDATA%\studyHack\runtime\{server,asr,tts}` 三个 venv——`server` 装 fastapi/uvicorn/python-multipart/pyyaml 并由它的 python 启动 sidecar；`asr`/`tts` 因 transformers pin 冲突**不合并**，合并只作日后评估。sidecar 解释器解析：`runtime\server` 的 python → 无则以内置 python 兜底并明确报"环境未安装"，不得静默运行。
4. **模型来源与磁盘预算**：模型走 `HF_ENDPOINT=https://hf-mirror.com` 落 `<数据目录>/models`；磁盘预算 ≈26G（runtime venv ≈11G + 模型 ≈15G），`<数据目录>` 与 `%APPDATA%` 分盘时各自独立预检。T-035（首次引导下载/装环境）与 T-029（工作流按需下载）共用同一 manifest schema 与下载器，不设两套。

### 11.3 安装态落点、ACL 与生命周期（T-038～T-044，2026-12-02）

- **权威布局**：`<安装目录>\runtime\{server,asr,tts,logs,cache}`、`<安装目录>\models`；数据目录仅 `jobs/`、`voices/`；`settings.json` 与 `onboarding.json` 在 `%APPDATA%\DubStudio`（旧 `%APPDATA%\studyHack` 不读取、不迁移、可手工删除）。venv 仍为三个（server/asr/tts），不合并。
- **ACL**：`$INSTDIR` 根 Users `(RX)`，仅 `runtime`、`models` 追加 `(OI)(CI)(M)`；安装/升级幂等，失败 `Abort`；不提升权限、不放开 `resources/`。
- **解析（单一真源在 Electron 主进程）**：`app.isPackaged` 为真 → 固定 `<exeDir>\runtime|models`，忽略 `STUDYHACK_RUNTIME_ROOT`/`STUDYHACK_MODELS_DIR`/`settings.runtime_directory` 并可见记录；为假 → env（非空绝对）→ legacy `%APPDATA%\studyHack\runtime`（models 回退 `<repo>/models`）。sidecar 始终显式注入两 env，bootstrap/自检始终显式传 `--runtime-root`/`--models-dir`；python 侧不猜路径，解释器顺序 runtime→dev→missing 不变。
- **向导①**：运行时路径只读展示，无选择/编辑/恢复默认控件；数据目录仍可选（jobs/voices）；旧 `%APPDATA%\studyHack\runtime` 或旧数据目录中的 models/jobs/voices 仅只读列出，提示可手动删除，**不迁移、不沿用、不自动接管**。②`checksGate` 放行规则、③完成后留在③重试、④须 `ok===true` 不变。
- **品牌**：`appId=com.dubstudio.desktop`、`productName=DubStudio`；`userData` 固定 `%APPDATA%\DubStudio`（2026-12-02 收敛修订：与 `productName` 同源，旧 `%APPDATA%\studyHack` **不读取、不迁移、不删除、不写入**，可手工删除；升级用户首次启动重新走向导）；`studyhack:*` 通道、`studyHackDesktop` bridge、`STUDYHACK_*` env、`studyhack.last_job_id`、资源目录名、cookie/头名、ready-file 不变；新旧版可并存，互不改写对方目录。
- **生命周期**：升级只替换代码载荷，`runtime/`、`models/` 字节不变；卸载保留两目录（约 26G）并提示可手动删除；重装命中 manifest 时不重复下载、不重建 venv。
- **首装 pip**：所有 `pip install` 经 `_pip` 注入 `--constraint <server_dir>/runtime_constraints.txt`（`setuptools<81`）与 `--cache-dir <runtime>/cache/pip`；constraint 缺失 `runtime_constraint_missing`；失败诊断头尾保留（≤4000 字符），必须可见包名与错误类型；③ 文案“该步骤需要修复安装环境/安装包后才能继续”。
- **门禁**：单卡 verify 通过不等于收口；T-043 端到端（ACL→①→②→③→30s smoke→卸载保留→重装复用→旧版并存）为链末唯一收口，真实 26G/GPU/成片人工项未执行不得计 PASS。
