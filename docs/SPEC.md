# studyHack 项目规格

> **冻结 2026-11-28，Lead 批准**。本文件是本轮功能与质量契约；变更须重新走 Lead 批准。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**
> **修订冻结 2026-11-28（Phase 2），Lead 批准：音色管理/历史任务/刷新恢复/两层停顿策略/前端视觉精修。**
> **修订冻结 2026-11-28，Lead 批准：前端多视图信息架构（T-021）与 intra 停顿伪影修复（T-022）。**
> **修订冻结 2026-11-28，Lead 批准：T-021/T-022 收口，新增长字幕对话区（T-023）与独立 demo 站（T-024）。**
> **本轮 Lead 批准：T-023/T-024 功能收口，T-020 转为布局骨架与视觉重做，T-019 补视觉与布局验收。**
> **本轮 Lead 最终 PASS：T-013/T-015/T-014/T-016/T-017/T-018/T-019 改 DONE；T-020 已 DONE，不改。Phase 2 任务链闭合，T-025 不纳入。**

## 1. 目标与产品形态

输入英文课程视频，输出中文字幕、双语字幕和中文配音视频。系统是本机单机 `localhost`、单用户应用：React 单页前端调用 FastAPI 后端，由单 Runner 串行驱动现有 ASR、Stage1、完整单元自然 TTS、Compress 与 Render 流水线。

- 不引入数据库；运行状态、事件和文件清单一律落文件。
- 产物永久保留，直至用户自行删除。
- 竞赛提交需要可复现的完整项目；静态演示只能作为补充。
- 长字幕在任务详情中以独立限高对话区呈现，区外页面不得被字幕撑长；demo 为同包双入口的独立静态站，与真实端零 API 隔离。

## 2. 用户与场景

- 单用户在本机上传视频、选择音色、查看进度、取消任务并下载产物。
- 8GB 显存本地环境，模型顺序执行，API 进程不加载模型。
- 失败应明确可见；取消后不得遗留推理子进程。

## 3. 范围

### 3.1 当前范围

- 本机视频上传、磁盘空间预检与任务管理。
- Qwen3 ASR 转写与强制对齐、VAD、文本映射、NLP 精修、Ollama 仲裁。
- Stage0 survey；Stage1 语义切分、改写与缩短。
- 字幕切分、中英文翻译、双语 SRT。
- CosyVoice 完整单元自然中文 TTS、单元 manifest、VAD 区间持久化、峰值扫描与重合成。
- 视频运动分析与时间压缩（compress）：连续压缩图、无声压缩片、最终 WAV 与最终时间轴字幕。
- 英上中下双语字幕直接烧录、FFmpeg mux 合成。
- 双语/中文 SRT、WAV 与成片预览和下载。
- 独立 demo 静态站（T-024）：同包双入口、独立壳与 `/demo/`，一次构建产出真实 `dist/` 和静态 `dist/demo/`；仅用内置只读 job 与本地样片，资源相对引用，零 API、无运行时开关，真实端不暴露 demo 入口，backend 零配合。
- 长字幕对话区（T-023）：独立滚动区限高 `clamp(240px, 48dvh, 560px)`，支持全文搜索、命中/当前 cue 高亮、点击定位媒体、用户滚动暂停自动跟随与回当前、区域内键盘操作及刷新恢复 query/cue/follow；5000 cue 为性能闸门，本期不虚拟化、不改字幕/分段 API、不加依赖。
- 用户自传参考音频零样本音色：上传/列表（含 `kind`）/删除，存储于 `resource/voices/`；Runner 以 `--prompt-wav` 接线现有 TTS 入口，pipeline 零改动。
- 历史任务列表与删除（仅终态可删）；页面刷新后恢复最近任务进度（localStorage + SSE 全量回放）。
- 前端进度呈现增强、多视图信息架构、长字幕对话区、独立 demo 站与呈现层重做：工作台/任务库/任务详情三视图及导航/刷新恢复由 T-021 负责；T-023 扩展长字幕交互，T-024 建立独立静态 demo；两者功能已验收，T-020 已完成布局骨架与视觉重做，不扩展视图或路由。
- 前端进度无障碍口径（T-018）：保留现有六阶段、状态与阶段轨；百分比可仅用于进度条宽度及 ARIA 值/文本，不强制额外可见数字，也不重复堆叠同一进度信息。

### 3.2 非目标

- 多用户 SaaS、云端 GPU 推理、实时流式字幕。
- 浏览器端直接运行大模型。
- 数据库、公网部署和账号权限体系。
- ~~用户自传参考音频克隆仅保留为后续扩展边界~~：已纳入当前范围（Phase 2，T-013/T-014/T-016），见 §5 与 DESIGN §7.4。

## 4. 核心流程

1. 接收视频与 `voice_id`，先检查磁盘，再创建任务和作业目录。
2. 从输入视频提取 16kHz 单声道 WAV，执行 VAD 与 Qwen3 ASR，再基于 ASR 产出的源字幕执行 Stage0 survey（阶段序 ASR→survey）。
3. 使用 ForcedAligner 生成词级时间戳，将 ASR 词序列映射到字幕文本。
4. 执行 NLP-A/NLP-B、Ollama 仲裁、Stage1 语义切分/改写、字幕切分与翻译。
5. 生成英文 SRT、中文 SRT和双语 SRT。
6. Runner 调用唯一生产 TTS 入口 `pipeline/subtitle_to_audio.py`，按完整语义单元自然合成主音频；由双 venv 子进程串行执行 ASR/TTS，进程退出即卸载模型。产出自然中文 WAV/SRT、含单元源/自然区间及中英文本的 manifest 和 `vad_intervals.json`；峰值扫描、必要重合成并归一峰值 0.7，禁止截断。
7. Compress 读取源视频、VAD 区间、Stage1 完整单元及 TTS 自然时长/manifest，以 CPU 运动分析生成连续压缩图、无声压缩片、最终 WAV 和最终时间轴中/双语 SRT；压缩独占时间轴。
8. Render 仅按压缩图 mux 无声压缩片、最终 WAV 与 retimed 双语字幕，直接烧录英上中下字幕并校验最终时间轴和抽帧，不再做时间压缩或静音补足。

## 5. 输入输出与文件契约

- 输入：multipart 视频文件，仅 `.mp4`；单文件上限 **1 GiB = 1073741824 字节**（Lead 定值），超限返回 400 `upload_too_large`；保存前磁盘预检，不足返回 507。`voice_id` 默认 `voice_odette`，可为内置或用户上传音色。
- 音色上传（Lead 批准默认值全批）：仅 `.wav`；单文件上限 **20 MiB = 20971520 字节**；参考音频时长 **3–30s**；参考文本 ≤**500** 字；名称 ≤**40** 字；成功返回 **201**。校验失败 400，磁盘不足 507，重名/冲突 409。上传音色存储于 `resource/voices/{voice_id}/`（`prompt.wav` + `prompt.lab` + 元数据），内置音色仍在 `server/tts/voice_*`；音色项含 `kind` 字段区分内置/上传。仅上传音色可删；被 `queued/running/cancelling` 任务引用的上传音色拒删 **409 `voice_in_use`** 且目录保留，内置拒删 **409 `voice_not_deletable`**，不存在 404；不得级联删除任务，其余删除约束不变。
- 历史任务：`GET /api/jobs` 列出全部任务；`DELETE /api/jobs/{id}` 仅终态（`succeeded/failed/cancelled`）可删，`queued/running/cancelling` 均拒删 **409 `job_not_deletable`**；删除即移除整个作业目录（产物永久保留至用户自删的自删入口）。
- 刷新恢复：前端 localStorage 键名固定 **`studyhack.last_job_id`**；刷新后按该键查询任务并经 SSE 全量回放恢复进度，终态清除该键。
- 作业目录：`resource/jobs/{id}/{input,work,output,job.json,events.jsonl}`。
- 中间产物：survey、WAV、JSON、英文 SRT、中文 SRT、双语 SRT、TTS clips 与决策记录、单元 manifest、`vad_intervals.json`、连续压缩图、无声压缩片及最终时间轴中/双语 SRT。
- 可下载产物：`video`、`bilingual_srt`、`zh_srt`、`wav`。
- 阶段产物原子落盘、幂等重试；文件服务仅允许白名单作业路径，文件清单不使用数据库。

## 6. 质量红线

- 不丢失原始语义，专有名词优先保留英文并给出中文译名；Stage1 缩短必须保留术语、数字和限定条件。
- Stage1 是语义改写/缩短唯一 owner；TTS 不得改文本。
- 主链为**完整单元自然 TTS → compress → render**。废弃 C/A/B 塞槽、超槽回退、`apad` 静音补足及“源↔成片≤1帧/保源时长”旧不变量。
- TTS 输出自然中文 WAV/SRT、单元 manifest 和 `vad_intervals.json`；manifest 至少覆盖 `unit_id`（稳定序号，形如 `unit_0001`…）、源起止、自然起止、`natural_duration`、中文 text 及按单元源区间从源 SRT 汇集的英文 text。T-010 不改。
- 禁止截断音频、无上限 stretch、截断后保留旧 SRT；retimed SRT 必须与最终音频和压缩时间轴一致。
- 扫描峰值，异常句重合成，最终峰值归一到 0.7；TTS/VAD 用后卸载。
- Compress 以 CPU 5fps signalstats/帧差测运动：纯空白（非语音+静态）默认 8x；语音+静态按配音时长自由变速；语音+运动及非语音运动均限速≤1.2x。
- 配音更长允许视频减速<1x，以音频为主轴并慢放保可读性；单元间与单元内停顿均由 T-008 写入主音频（见下条），T-012 仅补运动限速超额静音，不叠加基线、不拉伸音频。
- 仅极长空白才裁切。以下数值均为 **Lead 批准默认值，可配置，实现时验证**：空白默认加速 8x；空白≥30s 才裁切且裁后残留≤2s；**单元间停顿 = clamp(源间隙 × 0.40, 0.30s, 1.20s)**（已实现，config 键 `stage2_dub.unit_pause_ratio/unit_pause_min_seconds/unit_pause_max_seconds`）；**单元内（源 cue 边界处）停顿 = clamp(源静音 × 0.40, 0.15s, 1.20s)**（Lead 批准方案 a，取代 `collapse_long_silences` 一刀压 150ms 旧策略；后处理安全修复归 T-022）；静态判定 YDIF<0.05 持续 3s。
- **音频拼接红线**：禁止硬零拼接和语音中插入停顿；intra 仅在真实低能量静音且 `source_gap>0` 时插入，落点两侧须为低能量窗口；静音/单元拼接必须使用 5–10ms 交叉淡化或低电平底噪，不得以单个最低幅度采样点直接填零。
- Compress 纯 CPU ffmpeg/opencv，不加载 GPU 模型；压缩映射必须连续，输出无声压缩片、最终 WAV 和最终时间轴中/双语 SRT。
- 字幕直接烧录，英文在上、中文在下；不得改用 `mov_text` 替代。Render 仅烧录/mux，Compress 独占时间轴。
- x264 CRF20/medium，保持源分辨率和帧率；AAC 48kHz/192kbps。
- 禁止 `apad` 静音补足和 `-shortest`。**新时长不变量**：成片视频、成片音频、容器三时长一致且等于压缩图终点，最终 WAV 也与之一致；上述时长两两差≤1 输出帧（25fps 时 1 帧=0.04s），不再比较源时长（成片故意比源短）。抽帧必须可见字幕。
- 字幕可读、时间轴连续、不重叠；关键阶段输出可审计 JSON 决策记录。
- 零源自然间隙以冻结帧承载：画面保持末帧（freeze 段，tpad clone），停顿由 T-008 音频间隙承担，压缩映射仍连续。Compress 可在显示层把单元级字幕再切分为英中成对 sub-cue（`split_cue_entry`），单元 span、音频与压缩图终点不变；审计含 `count/unit_count/sub_cues_added/split_units/unit_spans_preserved/readability`，`checks.subtitles.count` 语义为字幕条数。

## 7. 环境与生命周期要求

- Windows + Python 3.12，ASR 与 TTS 使用独立虚拟环境。
- 8GB NVIDIA 显卡；VAD、ASR、Aligner、TTS 按阶段加载并显式卸载/清缓存。
- 本机 Ollama 提供 Qwen3 4B 模型，调用设置 `keep_alive=0`。
- FFmpeg/FFprobe 本机已存在；安装契约只做存在性检查，不负责安装。
- 模型允许自动下载，但主路径是用户先重建环境；自动下载不作为开发期功能。

## 8. 已定事项与待定事项

已定：Web API 全路径与字段、文件任务状态模型、安装与启动边界、前端交互与视觉契约均见 DESIGN；无数据库；本机单用户；默认音色 `voice_odette`；本机应用仅做磁盘空间检查与不足提示（API 返回 507）；产物永久保留至用户自删。

已定（Lead 批准收口）：上传仅 `.mp4`，上限 1 GiB = 1073741824 字节，超限 400 `upload_too_large`；保存前磁盘预检，不足 507。原“上传不设人为大小上限”假设废弃。

已定（Phase 2，Lead 最终 PASS）：音色上传默认值全批（.wav/20MiB/3–30s/文本≤500/名称≤40/201）；音色 `kind` 字段；任务删除 `queued/running/cancelling` 均拒删 409 `job_not_deletable`；localStorage 键 `studyhack.last_job_id`；两层停顿措辞与 intra 拼接红线。后端链 T-013 ∥ T-015 → T-014、前端链 T-016→T-017→T-018→T-021→T-023→T-024→T-020、音频修复 T-022 及收口卡 T-019 均 DONE；T-020 已 DONE 不改，T-025 不纳入。错误码全部落在冻结集 400/404/409/507。

待定：**公网部署方案由 Lead 在 Phase 4 负责**，当前冻结范围不包含公网部署。

## 9. 后续扩展边界

用户自传参考音频克隆已纳入 Phase 2 当前范围（复用任务、音色和文件契约，见 §5 与 DESIGN §7.4）；本节原“只记录扩展可能性、不设计接口、不创建任务卡”条款对该项已被本轮修订取代。其余扩展仍须单独立项并走 Lead 批准。
