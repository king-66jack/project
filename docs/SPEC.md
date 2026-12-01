# studyHack 项目规格

> **冻结 2026-11-28，Lead 批准**。本文件是本轮功能与质量契约；变更须重新走 Lead 批准。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**
> **修订冻结 2026-11-28（Phase 2），Lead 批准：音色管理/历史任务/刷新恢复/两层停顿策略/前端视觉精修。**
> **修订冻结 2026-11-28，Lead 批准：前端多视图信息架构（T-021）与 intra 停顿伪影修复（T-022）。**
> **修订冻结 2026-11-28，Lead 批准：T-021/T-022 收口，新增长字幕对话区（T-023）与独立 demo 站（T-024）。**
> **本轮 Lead 批准：T-023/T-024 功能收口，T-020 转为布局骨架与视觉重做，T-019 补视觉与布局验收。**
> **本轮 Lead 最终 PASS：T-013/T-015/T-014/T-016/T-017/T-018/T-019 改 DONE；T-020 已 DONE，不改。Phase 2 任务链闭合；T-025 当时未纳入，现按后续独立批准建立 POST-P2 链。**
> **修订冻结 2026-11-28，Lead 批准：Phase 2 后独立新增 T-025 字幕密度与显示时长硬门，初版 TODO；本轮 Lead 最终确认改 DONE，正式测试由 verify 在 `tests/` 执行并通过。**
> **修订冻结 2026-11-28，Lead 批准保守方案 2：新增 T-026 TTS 峰值重试策略调整，初版 TODO；阈值 0.95、每单元最多重试 1 次，最终峰值 0.7 及自然 TTS/卸载不变量不变。**
> **2026-11-29 Lead 最终 PASS：T-026 改 DONE；本次真实 smoke 音频试听通过，verify 自动验收与新 Runner 真实链路均已收口。**
> **本轮 Lead 批准：新增 T-027 完整语义单元翻译、T-028 Electron 桌面壳、T-029 无 uv ResourceManager；三者初版 TODO，按 T-027 → T-028 → T-029 串行交付。**
> **2026-11-29 Lead 最终 PASS：T-027 改 DONE，Lead 确认“翻译通过了”；T-028/T-029 保持 TODO。**
> **修订冻结 2026-11-30，Lead 批准：新增 T-030 语义单元数字多重集与字面锚顺序门、T-031 TTS 单元最短 0.8s、T-032 启动 reconcile 与孤儿 cancelling 删除；三者初版 TODO，T-030 先于 T-031，T-032 并行。**
> **2026-11-30 Lead 拍板四个细节：(1) 数字门彻底放弃顺序核对，数字只按多重集值+次数，顺序由术语锚与 cue 边界投影保证；(2) T-031 下限值复用现有字幕门配置键 `stage3_compress.subtitle_gate.min_duration_seconds`，不新增第二份 0.8；(3) T-032 判定“任务仍活跃”不得只看 PID，必须核实进程命令行含该任务/runner 标记且启动时间合理，真活跃保持 cancelling 并 409、不杀进程，不活跃（含 PID 复用）落 cancelled；(4) `docs/ISSUES.md` 补记 2026-11-30 死机致任务 `20261130001528-f293baa8` 永久 cancelling、删除 409 的问题，与 T-032 关联，不改历史行。**
> **修订冻结 2026-12-02，Lead 批准（T-038～T-044）：(1) 安装目录 ACL 仅 `runtime\`、`models\` 对当前用户可写，代码/载荷只读；(2) `runtime` 与 `models` 并列落 `<安装目录>`；(3) `STUDYHACK_RUNTIME_ROOT` 仅开发态（`!app.isPackaged`）生效，安装态固定 `<安装目录>\runtime`，`models` 固定 `<安装目录>\models`；(4) `appId=com.dubstudio.desktop`，接受与旧版并存，`studyhack:*` 通道、`studyHackDesktop` bridge、`STUDYHACK_*` env、`studyhack.last_job_id` 等内部标识不改，只改用户可见文本；(5) 旧数据只在向导①只读提示、可手动删除，不做迁移/沿用（含旧 `%APPDATA%\studyHack` 下的 settings/onboarding：`userData` 已改为 `%APPDATA%\DubStudio`，升级用户首次启动重新走向导）；(6) 首装 pip 统一注入 `setuptools<81` constraint 并修复 stderr 截断。**

## 1. 目标与产品形态

输入英文课程视频，输出中文字幕、双语字幕和中文配音视频。系统是本机单机 `localhost`、单用户应用：React 单页前端调用 FastAPI 后端，由单 Runner 串行驱动现有 ASR、Stage1、完整单元自然 TTS、Compress 与 Render 流水线。

- 不引入数据库；运行状态、事件和文件清单一律落文件。
- 产物永久保留，直至用户自行删除。
- 竞赛提交需要可复现的完整项目；静态演示只能作为补充。
- 长字幕在任务详情中以独立限高对话区呈现，区外页面不得被字幕撑长；demo 为同包双入口的独立静态站，与真实端零 API 隔离。
- 首版交付 Windows 每用户 Electron 安装包：渲染层尽量复用 `web/dist`，FastAPI 经随机本地端口与随机令牌提供同源静态页/API；**安装目录代码与载荷只读，仅 `runtime\` 与 `models\` 对当前用户可写**（2026-12-02 修订，取代“安装目录只读”旧表述）；用户数据目录可选（承载 jobs/voices）。正式运行时最终不再依赖 uv；Ollama 仍为外部服务。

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
- Compress 字幕密度与显示时长硬门（T-025，POST-P2）：最终中/双语 SRT 过门后方可进入 Render；不可满足时明确失败并保留审计。
- 英上中下双语字幕直接烧录、FFmpeg mux 合成。
- 双语/中文 SRT、WAV 与成片预览和下载。
- 独立 demo 静态站（T-024）：同包双入口、独立壳与 `/demo/`，一次构建产出真实 `dist/` 和静态 `dist/demo/`；仅用内置只读 job 与本地样片，资源相对引用，零 API、无运行时开关，真实端不暴露 demo 入口，backend 零配合。
- 长字幕对话区（T-023）：独立滚动区限高 `clamp(240px, 48dvh, 560px)`，支持全文搜索、命中/当前 cue 高亮、点击定位媒体、用户滚动暂停自动跟随与回当前、区域内键盘操作及刷新恢复 query/cue/follow；5000 cue 为性能闸门，本期不虚拟化、不改字幕/分段 API、不加依赖。
- 用户自传参考音频零样本音色：上传/列表（含 `kind`）/删除，存储于 `resource/voices/`；Runner 以 `--prompt-wav` 接线现有 TTS 入口，pipeline 零改动。
- 历史任务列表与删除（仅终态可删）；页面刷新后恢复最近任务进度（localStorage + SSE 全量回放）。
- 前端进度呈现增强、多视图信息架构、长字幕对话区、独立 demo 站与呈现层重做：工作台/任务库/任务详情三视图及导航/刷新恢复由 T-021 负责；T-023 扩展长字幕交互，T-024 建立独立静态 demo；两者功能已验收，T-020 已完成布局骨架与视觉重做，不扩展视图或路由。
- 前端进度无障碍口径（T-018）：保留现有六阶段、状态与阶段轨；百分比可仅用于进度条宽度及 ARIA 值/文本，不强制额外可见数字，也不重复堆叠同一进度信息。
- 完整语义单元翻译（T-027，DONE；2026-11-29 Lead 最终 PASS）：翻译前以词级对齐和源 cue 构建 `unit_id/word_span/source_cue_ids/en_text` 完整单元；单元整体进出 LLM，译后确定性回映射到源 cue。源 token 与目标映射不重不漏，数字/术语为硬门；缺译、超预算或不可映射时受控失败，禁止逐 cue 补救。
- Electron 桌面壳（T-028）：壳位于 `web/desktop/`，复用现有 `web/dist`；FastAPI 同源托管、随机 loopback 端口与每轮随机令牌、`/api/health`、Python sidecar 进程树退出清理；验证 SSE、Range 与 1 GiB 上传。提供每用户安装包与可选数据目录，不改 pipeline 算法。
- 无 uv 资源管理（T-029）：应用安装目录中**代码与载荷只读，仅 `runtime\`、`models\` 可写**；用户数据目录管理 jobs/voices 等按需资源。〔2026-11-30 T-035 增补；不重开原段落 DONE 语义〕其中 base runtime 与 FFmpeg 位置改由 T-035 接管：runtime 在 `%APPDATA%\studyHack\runtime`、ffmpeg 取安装目录；T-029 只管 models/jobs/voices/cache 等按需资源。**〔2026-12-02 T-038～T-040 增补；不重开原段落 DONE 语义〕**上句“runtime 在 `%APPDATA%`”已被取代：`runtime` 与 `models` 并列固定为 `<安装目录>\runtime`、`<安装目录>\models`，数据目录只留 jobs/voices/settings；`STUDYHACK_RUNTIME_ROOT` 仅开发态生效，安装态不得改根；旧 `%APPDATA%\studyHack\runtime` 与旧数据目录不迁移、不沿用，仅在向导①只读提示可手动删除。使用内嵌 Python、venv/pip、固定 requirements/wheelhouse，按硬件选择 CUDA wheel；manifest 记录 revision/文件/大小/SHA256，支持镜像、`.part` 断点续传与按工作流下载模型。先支持 NVIDIA 8GB/CUDA，Ollama 外部；旧 uv 启动路径与现有 venv 保留至 T-029 验证通过后才迁移。

### 3.2 非目标

- 多用户 SaaS、云端 GPU 推理、实时流式字幕。
- 浏览器端直接运行大模型。
- 数据库、公网部署和账号权限体系。
- ~~用户自传参考音频克隆仅保留为后续扩展边界~~：已纳入当前范围（Phase 2，T-013/T-014/T-016），见 §5 与 DESIGN §7.4。

## 4. 核心流程

1. 接收视频与 `voice_id`，先检查磁盘，再创建任务和作业目录。
2. 从输入视频提取 16kHz 单声道 WAV，执行 VAD 与 Qwen3 ASR，再基于 ASR 产出的源字幕执行 Stage0 survey（阶段序 ASR→survey）。
3. 使用 ForcedAligner 生成词级时间戳，将 ASR 词序列映射到字幕文本。
4. 执行 NLP-A/NLP-B、Ollama 仲裁、Stage1 语义切分/改写、字幕切分；翻译前构建完整语义单元，整单元送入 LLM，再按确定性映射回源 cue，数字/术语校验通过后才生成双语字幕。
5. 生成英文 SRT、中文 SRT和双语 SRT。
6. Runner 调用唯一生产 TTS 入口 `pipeline/subtitle_to_audio.py`，按完整语义单元自然合成主音频；由双 venv 子进程串行执行 ASR/TTS，进程退出即卸载模型。产出自然中文 WAV/SRT、含单元源/自然区间及中英文本的 manifest 和 `vad_intervals.json`；按 T-026 仅对原始单元峰值 **>0.95** 者最多重合成 **1 次**，保留最低峰值 take，拼接后全片统一归一峰值 0.7，禁止截断。
7. Compress 读取源视频、VAD 区间、Stage1 完整单元及 TTS 自然时长/manifest，以 CPU 运动分析生成连续压缩图、无声压缩片、最终 WAV 和最终时间轴中/双语 SRT；压缩独占时间轴。写 SRT 前执行 T-025 字幕硬门，失败即停止且不发布超限字幕。
8. Render 仅按压缩图 mux 无声压缩片、最终 WAV 与已过 T-025 硬门的 retimed 双语字幕，直接烧录英上中下字幕并校验最终时间轴和抽帧，不再做时间压缩或静音补足。

## 5. 输入输出与文件契约

- 输入：multipart 视频文件，仅 `.mp4`；单文件上限 **1 GiB = 1073741824 字节**（Lead 定值），超限返回 400 `upload_too_large`；保存前磁盘预检，不足返回 507。`voice_id` 默认 `voice_odette`，可为内置或用户上传音色。
- 音色上传（Lead 批准默认值全批）：仅 `.wav`；单文件上限 **20 MiB = 20971520 字节**；参考音频时长 **3–30s**；参考文本 ≤**500** 字；名称 ≤**40** 字；成功返回 **201**。校验失败 400，磁盘不足 507，重名/冲突 409。上传音色存储于 `resource/voices/{voice_id}/`（`prompt.wav` + `prompt.lab` + 元数据），内置音色仍在 `server/tts/voice_*`；音色项含 `kind` 字段区分内置/上传。仅上传音色可删；被 `queued/running/cancelling` 任务引用的上传音色拒删 **409 `voice_in_use`** 且目录保留，内置拒删 **409 `voice_not_deletable`**，不存在 404；不得级联删除任务，其余删除约束不变。
- 历史任务：`GET /api/jobs` 列出全部任务；`DELETE /api/jobs/{id}` 仅终态（`succeeded/failed/cancelled`）可删，`queued/running/cancelling` 均拒删 **409 `job_not_deletable`**；删除即移除整个作业目录（产物永久保留至用户自删的自删入口）。**〔2026-11-30 T-032 增补；DONE 不重开原段落语义〕**唯一例外：`cancelling` 任务在启动 reconcile 确认无活动 runner/子进程后已落 `cancelled` 的，按终态可删；若 reconcile 判定仍活跃，则保持 `cancelling` 并继续 409，且不得杀进程。`queued/running` 仍一律 409。
- 刷新恢复：前端 localStorage 键名固定 **`studyhack.last_job_id`**；刷新后按该键查询任务并经 SSE 全量回放恢复进度，终态清除该键。
- 作业目录：`resource/jobs/{id}/{input,work,output,job.json,events.jsonl}`；桌面安装版该根目录改指用户选定的数据目录，契约字段与永久保留规则不变。**〔2026-12-02 增补〕**数据目录只承载 `jobs/`、`voices/` 与 settings；`runtime/`、`models/` 固定在同一安装目录下与代码载荷并列。
- 翻译语义单元：至少包含 `unit_id`、`word_span`、`source_cue_ids`、完整 `en_text`，并保留源 token 覆盖与译后 cue 回映射审计。单元按源序连续、不重叠且完整覆盖源 cue/token；每个源 cue 只归属一个单元，不得为适配预算切开完整单元。LLM 响应按 `unit_id` 精确匹配，译文片段回映射须单调、完整、无重复；数字与术语按冻结硬门校验。失败时保留单元、原始响应、违规项与映射诊断，不发布部分成功的双语字幕。**〔2026-11-30 T-030 增补；DONE 不重开原段落语义〕**数字硬门按**多重集（值 + 次数）**核对，取消原“出现顺序”核对；顺序正确性由术语锚、字面（专有名词/ASCII 大写）锚的源序约束与源 cue/token 边界投影保证，不得因此放宽值与次数。数字位置锚仅作确定性提示（同值第 k 次对第 k 次），不得单独以“顺序不符”判失败。`SEMANTIC_SCHEMA_VERSION` 不 bump；`numeric_occurrences` 不计入 `contract_fingerprint` 的现状保留。
- 中间产物：survey、WAV、JSON、英文 SRT、中文 SRT、双语 SRT、TTS clips 与决策记录、单元 manifest、`vad_intervals.json`、连续压缩图、无声压缩片及最终时间轴中/双语 SRT；T-025 失败时另保留 `subtitle_gate_failure.json`，仅作审计、不登记为可下载产物。
- 可下载产物：`video`、`bilingual_srt`、`zh_srt`、`wav`。
- 阶段产物原子落盘、幂等重试；文件服务仅允许白名单作业路径，文件清单不使用数据库。

## 6. 质量红线

- 不丢失原始语义，专有名词优先保留英文并给出中文译名；Stage1 缩短必须保留术语、数字和限定条件。
- Stage1 是语义改写/缩短唯一 owner；TTS 不得改文本。
- **完整语义单元翻译硬门（T-027，DONE；2026-11-29 Lead 最终 PASS）**：禁止逐 cue 补译、英文-only 成功、空串缓存后继续、截断响应或为过预算拆单元。仅允许对同一完整单元做配置内的有限重试；重试仍缺译/超预算/不可映射时，翻译阶段受控失败，Runner 落入 `stage1` 失败态并保留审计。Stage1、TTS、Compress、Render 的既有契约不重开。**〔2026-11-30 T-030 增补；DONE 不重开原段落语义〕**本红线补充：数字硬门只核对多重集值与次数、不核对顺序；术语硬门与字面锚顺序约束保留；整句语义单元进出 LLM、`translate.compress_max_retries` 内有限重试与失败语义不变；仍禁止 per-cue 回退、拆单元、放宽值与次数或把顺序不符降级为 warning。
- 主链为**完整单元自然 TTS → compress → render**。废弃 C/A/B 塞槽、超槽回退、`apad` 静音补足及“源↔成片≤1帧/保源时长”旧不变量。
- TTS 输出自然中文 WAV/SRT、单元 manifest 和 `vad_intervals.json`；manifest 至少覆盖 `unit_id`（稳定序号，形如 `unit_0001`…）、源起止、自然起止、`natural_duration`、中文 text 及按单元源区间从源 SRT 汇集的英文 text。T-010 不改。**〔2026-11-30 T-031 增补；DONE 不重开原段落语义〕**每个单元的自然时长下限复用现有字幕门配置键 `stage3_compress.subtitle_gate.min_duration_seconds`（当前 0.8s），不新增 `stage2_dub` 下第二份下限键；不足者在单元尾补低电平/淡化静音至下限，计入 `natural_duration` 与自然采样数，禁止硬零、拉伸、截断或改文本。
- 禁止截断音频、无上限 stretch、截断后保留旧 SRT；retimed SRT 必须与最终音频和压缩时间轴一致。
- **TTS 峰值重试（T-026，Lead 批准保守方案 2，DONE；Lead 试听 PASS）**：`stage2_dub.peak_fix_threshold=0.95`、`peak_fix_retries=1`、`peak_target=0.7`。按完整语义单元逐个扫描原始合成 take 的绝对峰值；**peak≤0.95 不重试，peak>0.95 恰好重试 1 次**，每单元最多 2 次合成（初次+至多 1 次重试），`peak_fix_attempts` 记重试次数且 ∈{0,1}。所有 take 只比较原始峰值，保留最低峰值 take；并列保留先合成者，不因后次峰值相同而替换。重试后仍 >0.95 时停止，保留最低峰值 take 并继续全片统一归一，不得追加重试、截峰、截断或判失败。完成单元拼接与既有停顿时序后，仅对全片执行一次峰值归一至 0.7，gain 全片共用；禁止逐单元归一、用目标 0.7 作为重试阈值或改动自然时长。缺键、类型错误、非有限值、`threshold/target` 非 `(0,1]`、`target>threshold`、retries 非非负整数均受控失败，不回落旧默认值。完整语义单元自然 TTS、文本不改、manifest/VAD、两层停顿与安全拼接、8GB GPU 串行、VAD/TTS 显式卸载均不变；实现边界与验收见 DESIGN §5.11、§10 和 T-026 任务卡。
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
- **字幕密度与显示时长硬门（T-025，Phase 2 后独立链，DONE）**：最终中/双语 SRT 的英文每行≤**42** 字符、中文每行≤**20** 字符，每条≤**2** 行，每条显示时长≥**0.8s**；42/20/2/0.8 为含边界合格值。字符按 Unicode code point 计数（Python `len`），空格、标点、数字计入，显式换行不计，组合字符逐 code point 计；中文 SRT 与双语 SRT 分别独立验收。只允许在冻结 unit span 内重排换行、拆分英中成对 sub-cue、调整显示时间；不得改配音音频、`compress_map`、unit span 或总时长。英中必须逐条配对且顺序/文本序列不丢失，禁止叠字、截字、缩字、改写或静默保留超限内容。现有时间轴无法同时满足时，Compress 必须受控失败，保留失败审计及原始输入，不得降级为 warning 或输出超限 SRT。Lead 已最终确认实现与 verify 验收通过；字符口径、边界、错误语义、审计与验收见 DESIGN §5.10、§9 和 `docs/tasks/T-025-subtitle-density-gate.md`。

## 7. 环境与生命周期要求

- Windows + Python 3.12，ASR 与 TTS 使用独立虚拟环境。开发/旧启动路径继续使用现有 `server/asr/.venv`、`server/tts/.venv` 与 uv；T-029 验证通过前不得删除或改写它们。
- 8GB NVIDIA 显卡；VAD、ASR、Aligner、TTS 按阶段加载并显式卸载/清缓存。T-029 首版仅支持 NVIDIA 8GB/CUDA，硬件不满足时明确失败，不静默降级 CPU。
- 本机 Ollama 提供 Qwen3 4B 模型，调用设置 `keep_alive=0`；桌面安装包不捆绑、不安装 Ollama，只检查配置端点与模型可用性。
- 旧开发路径的 FFmpeg/FFprobe 仍只做存在性检查；T-029 新安装路径由 ResourceManager 在用户数据目录中管理 FFmpeg/FFprobe，不写系统目录。〔2026-11-30 T-035 增补；不重开原段落 DONE 语义〕该项由 T-035 取代：ffmpeg/ffprobe 随安装包分发（安装目录 `ffmpeg/bin`），不由 ResourceManager 安装在数据目录。
- 旧开发路径不把模型自动下载当功能；T-028/T-029 安装版支持首次启动下载运行时，并按工作流下载 ASR/Aligner/TTS 模型。所有下载经 manifest 校验 revision、大小与 SHA-256，支持镜像和 `.part` 续传。
- T-029 实现阶段双轨共存：只有无 uv 新路径在干净 Windows 环境通过 verify 后，才允许把默认启动/安装迁移到 ResourceManager；旧 uv 文件与现有 venv 的物理清理不在本卡授权范围。
- **安装目录写边界与文件落点〔2026-12-02 T-038～T-042 增补；不重开原段落 DONE 语义〕**：安装目录仅 `runtime\`、`models\` 对当前用户可写（Users 为 Modify），代码、`resources\`、`app.asar`、内置 Python 与 ffmpeg 保持只读；安装/升级必须幂等重套 ACL 且不重置两目录内容，卸载只删代码载荷、保留 `runtime\`、`models\`（约 26G），由用户手动删除。运行时 venv、logs、scoped pip 缓存落 `runtime\`；模型、HF 临时/快照落 `models\`；任何对只读区的写入必须受控失败 `install_dir_readonly` 并在向导③可见。首装所有 pip 安装必须注入 `server/runtime_constraints.txt`（内容 `setuptools<81`），缺失即 `runtime_constraint_missing`；pip 失败诊断须保留包名与错误类型，不得只用 400 字符尾部。
- **安装态根解析〔2026-12-02 T-039/T-040 增补〕**：`STUDYHACK_RUNTIME_ROOT`、`STUDYHACK_MODELS_DIR` 仅开发态（`!app.isPackaged`）可覆盖；安装态固定 `<安装目录>\runtime`、`<安装目录>\models`，运行中忽略外部 env 并可见记录；`settings.runtime_directory` 不再消费，向导①不再提供运行时目录选择，只读展示并提示旧数据可手动删除、不迁移、不沿用。品牌 `appId=com.dubstudio.desktop`、用户可见名 `DubStudio`，`userData` 固定 `%APPDATA%\DubStudio`（2026-12-02 收敛修订：旧 `%APPDATA%\studyHack` 不读取、不迁移、可手工删除，升级用户首次启动重新走向导）；内部标识（`studyhack:*` 通道、`studyHackDesktop` bridge、`STUDYHACK_*` env、`studyhack.last_job_id`）不变，新旧版可并存。

## 8. 已定事项与待定事项

已定：Web API 全路径与字段、文件任务状态模型、安装与启动边界、前端交互与视觉契约均见 DESIGN；无数据库；本机单用户；默认音色 `voice_odette`；本机应用仅做磁盘空间检查与不足提示（API 返回 507）；产物永久保留至用户自删。

已定（Lead 批准收口）：上传仅 `.mp4`，上限 1 GiB = 1073741824 字节，超限 400 `upload_too_large`；保存前磁盘预检，不足 507。原“上传不设人为大小上限”假设废弃。

已定（Phase 2，Lead 最终 PASS）：音色上传默认值全批（.wav/20MiB/3–30s/文本≤500/名称≤40/201）；音色 `kind` 字段；任务删除 `queued/running/cancelling` 均拒删 409 `job_not_deletable`；localStorage 键 `studyhack.last_job_id`；两层停顿措辞与 intra 拼接红线。后端链 T-013 ∥ T-015 → T-014、前端链 T-016→T-017→T-018→T-021→T-023→T-024→T-020、音频修复 T-022 及收口卡 T-019 均 DONE；T-020 已 DONE 不改。错误码全部落在冻结集 400/404/409/507。

已定（Lead 最终确认，POST-P2）：T-025 字幕密度与显示时长硬门已 DONE。实现仅 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`，正式测试仅 `tests/`；limits/unicode、pairing/invariants、failure/CLI、Runner、压缩回归、前端与 server Runner/API 回归均通过，全量 **695 passed / 30 skipped**，30 秒真实样片 **Compress→Render PASS**。详见 §6、DESIGN §5.10、§10 与 T-025 任务卡。

已定（Lead 最终 PASS，T-026 DONE）：TTS 峰值重试阈值由 0.85 收紧为 0.95、每单元最大重试由 2 降为 1；最终目标峰值 0.7、最低峰值 take、全片统一归一、完整语义单元自然 TTS、8GB GPU 串行与 VAD/TTS 显式卸载不变。pipeline 实现只允许改 `pipeline/config.yaml` 的 `stage2_dub.peak_fix_threshold/peak_fix_retries` 与 `pipeline/subtitle_to_audio.py` 必要读取/校验；正式测试归 verify 在 `tests/`。

T-026 收口证据（2026-11-29）：全量 **758 passed / 30 skipped**（skip 不计通过）；新 Runner 真实 run 为 `tests/.real_t007/20261129T081521-26566978`，job `20261129161522-aa4bc421`，最终峰值约 **0.7**、重试 **0**，GPU allocated **3482353152→25559040**。真实样片未触发 >0.95，边界由自动测试覆盖。Lead 本次真实 smoke 试听 **PASS（音频通过）**。API unittest 因环境缺 `httpx` 记 **INCONCLUSIVE**，未改环境或 lock。详见 DESIGN §5.11、§10 与 T-026 任务卡。

已定（本轮 Lead 最终确认，T-027 DONE）：T-027 完整语义单元翻译已收口，Lead 确认“翻译通过了”；Stage1/TTS/Compress/Render 既有契约不重开。串行顺序 **T-027 → T-028 → T-029**，每卡实现后由 verify 在 `tests/` 正式验收；跑模型/安装 smoke 不得并行。YouDub-Desktop 仅可借鉴进程/环境分层原则，禁止复制代码或视觉。

T-027 收口证据（2026-11-29）：全量 **830 passed / 30 skipped（skip 不计通过）/ 6 subtests passed**；新真实 run `tests/.real_t007/20261129T102359-522fd82f`，job `20261129182400-13569d2e`；smoke30 第 **6–8 条完整语义、数字、YouTube 归属正确**，**六阶段、四产物齐全**。详见 DESIGN §5.12、§10 与 `docs/tasks/T-027-translation-semantic-units.md`。

已定（2026-11-30 Lead 批准，T-030/T-031/T-032 初版 TODO）：
- **T-030 语义单元数字多重集与字面锚顺序门**：T-027 基线内只改数字门与锚顺序判定；数字按多重集值与次数核对、彻底放弃顺序核对，顺序由术语锚、字面锚与 cue 边界投影保证；术语硬门、有限重试次数与失败语义、整句语义单元进 LLM 不变；禁 per-cue 回退；不 bump `SEMANTIC_SCHEMA_VERSION`；`numeric_occurrences` 不进 `contract_fingerprint` 的现状保留。见 DESIGN §5.12 增补与 T-030 任务卡。
- **T-031 TTS 单元最短 0.8s**：复用现有 `stage3_compress.subtitle_gate.min_duration_seconds` 作为上游下限，不新增第二份键；不足单元仅以低电平/淡化静音在尾部补足，计入 `natural_duration`/自然采样数；不碰字幕门与 799/800ms 边界测试，禁硬零、拉伸、截断、改文本。见 DESIGN §5.13 与 T-031 任务卡。
- **T-032 启动 reconcile 与孤儿 cancelling 删除**：应用启动时对 `cancelling` 任务判定是否仍有活跃 runner/子进程；真活跃保持 `cancelling` 并 409、不杀进程，不活跃（含 PID 被复用）落 `cancelled`；reconcile 只写 `job.json` 与 `events.jsonl`，不动目录与产物；状态枚举保持 6 值、不加 `interrupted`；删除仅对确认无活动 runner/子进程的 `cancelling` 放行，`queued/running` 仍 409。见 DESIGN §7.3/§7.7/§9 增补与 T-032 任务卡。
- **关联问题**：2026-11-30 死机致任务 `20261130001528-f293baa8` 永久 `cancelling`、删除 409，记录于 `docs/ISSUES.md`，由 T-032 修复；不改历史行。

已定（T-028/T-029 保持 TODO）：T-028 建立 Electron 同源桌面壳、随机端口/令牌、sidecar 清理、每用户安装与可选数据目录；T-029 建立无 uv ResourceManager、只读安装目录、用户数据分层、内嵌 Python/venv/pip/wheelhouse、CUDA 硬件选轮、manifest/镜像/断点续传/按工作流模型下载；均待 T-027 收口后按串行链推进。

已定（2026-12-02 Lead 批准，T-038～T-044 初版；T-044 IN_PROGRESS）：
- **安装目录 ACL（T-038）**：`$INSTDIR` 根对 Users 只 `(RX)`，仅 `runtime\`、`models\` 追加 `(OI)(CI)(M)`；安装/升级幂等，不提升权限，不放开 `resources/`。
- **落点（T-039）**：`runtime`、`models` 并列落 `<安装目录>`；`runtime_bootstrap` 增 `--models-dir`，plan 增 `models_root`，模型步骤 `writes="models_root"`；数据目录只留 jobs/voices/settings。
- **解析与①（T-040）**：安装态固定根、env 仅开发态生效并可见记录；停用 `settings.runtime_directory`；① 运行时只读展示，旧数据只读提示、可手动删除、不迁移/不沿用；②放行规则与 `ok` 定义不变。
- **品牌（T-041）**：`appId=com.dubstudio.desktop`、用户可见名 `DubStudio`；`userData` 固定 `%APPDATA%\DubStudio`（2026-12-02 收敛修订；旧 `%APPDATA%\studyHack` 不读取、不迁移、可手工删除，升级用户首次启动重新走向导）；通道/bridge/env/localStorage 键零改动；新旧版并存。
- **升级/卸载与写路径（T-042）**：卸载保留 `runtime\`、`models\`；升级不重置；pip 缓存/临时文件落 runtime/models，只读写入受控失败 `install_dir_readonly`。
- **端到端门禁（T-043）**：ACL→①→②→③→30s smoke→卸载保留→重装复用→旧版并存；真实 26G/GPU/成片为 Lead 人工项。
- **pip 构建确定性（T-044）**：所有 pip install 注入 `server/runtime_constraints.txt`（`setuptools<81`），修复 `openai-whisper==20231117` 隔离构建崩溃；stderr 截断改为头尾保留以显示包名；③失败文案改为“该步骤需要修复安装环境/安装包后才能继续”。
- **派单顺序**：T-044 → T-039 → T-038 → T-040 ∥ T-041 → T-042 → T-043。

已定（T-037 部分取代）：②放行规则（可安装类 FAIL 放行、非安装类 FAIL/UNKNOWN 阻断、`ok` 不变）与③完成后自动重检并留在③重试继续有效；`runtime_directory` 三档解析、①运行时目录校验、`appId=com.studyhack.desktop` 分别由 T-039/T-040、T-041 取代，人工验收由 T-043 接管。详见 `docs/tasks/T-037-wizard-gating-runtime-location.md` 顶部标注。

待定：**公网部署方案由 Lead 在 Phase 4 负责**，当前冻结范围不包含公网部署。

## 9. 后续扩展边界

用户自传参考音频克隆已纳入 Phase 2 当前范围（复用任务、音色和文件契约，见 §5 与 DESIGN §7.4）；本节原“只记录扩展可能性、不设计接口、不创建任务卡”条款对该项已被本轮修订取代。其余扩展仍须单独立项并走 Lead 批准。
