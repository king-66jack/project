# 任务列表

> 冻结 2026-11-28，Lead 批准。状态：TODO / IN_PROGRESS / DONE / BLOCKED。详细契约见对应任务卡。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**
> **修订冻结 2026-11-28（Phase 2），Lead 批准：T-013～T-020 音色/历史/刷新恢复/体验与视觉精修。**
> **修订冻结 2026-11-28，Lead 批准：T-021 多视图信息架构与 T-022 intra 音频伪影修复。**
> **修订冻结 2026-11-28，Lead 批准：T-021/T-022 收口，新增长字幕对话区（T-023）与独立 demo 站（T-024）。**
> **本轮 Lead 批准：T-023/T-024 改 DONE，T-020 改为布局骨架与视觉重做，T-019 补 1440/390 视觉验收。**
> **本轮 Lead 最终 PASS：T-013/T-015/T-014/T-016/T-017/T-018/T-019 改 DONE；T-020 已 DONE，不改。Phase 2 任务链闭合；T-025 当时未纳入，现按后续独立批准建立 POST-P2 链。**
> **修订冻结 2026-11-28，Lead 批准：新增 T-025 字幕密度与显示时长硬门，初版 TODO；本轮 Lead 最终确认改 DONE，实现与 verify 验收均已收口。**
> **修订冻结 2026-11-28，Lead 批准保守方案 2：新增 T-026 TTS 峰值重试策略调整，初版 TODO；实现→verify→Lead 试听串行收口。**
> **2026-11-29 Lead 最终 PASS：T-026 改 DONE；本次真实 smoke 音频试听通过，verify 自动验收与新 Runner 真实链路均已收口。**
> **本轮 Lead 批准：新增 T-027/T-028/T-029，初版均 TODO；T-027 bug 优先，按 T-027 → T-028 → T-029 串行交付。**
> **2026-11-29 Lead 最终 PASS：T-027 改 DONE，Lead 确认“翻译通过了”；T-028/T-029 保持 TODO。**
> **2026-11-30 Lead 批准：新增 T-030/T-031/T-032，初版均 TODO；T-030 先于 T-031，T-032 并行。数字门只按多重集值+次数；T-031 复用字幕门 `min_duration_seconds` 不新增第二份 0.8；T-032 活跃判定须核实命令行标记与启动时间（防 PID 复用），真活跃不杀、保持 cancelling 并 409；ISSUES 补记 `20261130001528-f293baa8`。**
> **2026-12-02 Lead 批准安装态收口链：T-038 ACL（仅 runtime/models 可写）、T-039 运行时与模型落 `<安装目录>`、T-040 解析与①旧数据语义、T-041 品牌与 appId、T-042 升级/卸载保留与写路径、T-043 端到端验收；另紧急新增 T-044 pip 构建确定性修复（IN_PROGRESS）。派单顺序：T-044 → T-039 → T-038 → T-040 ∥ T-041 → T-042 → T-043。T-037 的 runtime 可选目录/appId/人工验收章节被取代，②放行规则保留。**
> **2026-12-02 收口回填（architect，仅 `docs/`）：T-044/T-039/T-038/T-040/T-041/T-042 改 DONE（各卡“验收记录”为自动证据，真实 26G 首装/GPU/成片/打包启动等仍标“人工待办”，未计 PASS）；T-043 改 IN_PROGRESS——其验收脚本 `tests/web/verify_t043_end_to_end.ps1`、`tests/server/test_t043_consistency.py` 截至本次回填在 `tests/` 中不存在，端到端门禁未执行。全量回归 GO（见“安装态收口链”末条）。**
> **2026-12-02 复验回填（architect，仅 `docs/`）：T-043 验收脚本已落盘并实跑——`tests/server/test_t043_consistency.py` **12 passed**；`tests/web/verify_t043_end_to_end.ps1` 编排 **RESULT=PASS**（7 项 MANUAL 未执行、build 默认 SKIP）。重打包 `npm --prefix web run desktop:build` exit 0、242 秒，产物 `web/desktop/release/DubStudio-0.1.0-x64-setup.exe` 209.3 MiB（219,417,890 B，2026-12-01 02:58:53），SHA256 `434983F482E80F5CA74F155326F22C703B105A4A9569F73A75244DE83BFC008F`；载荷核验 7 项 PASS。故 T-043 改 **DONE（自动化；人工待办）**，结论“自动化 GO，人工待办”，人工项一律未执行、不计 PASS。T-038 自动证据计数由 23 项修正为 **25 项**（判据拆分，非放宽）。**

## 总览

| ID | 标题 | 负责 | 状态 | 依赖 | 并行组 |
|---|---|---|---|---|---|
| T-001 | 30 秒真实链路 smoke | verify | DONE | 无 | 历史 |
| T-002 | 路径与文档契约 | architect | DONE | 无 | 历史 |
| T-010 | Stage1 语义切分与缩短 | pipeline | DONE | 无 | G0，最先 |
| T-008 | 完整单元自然 TTS 与 VAD/TTS 卸载 | pipeline | DONE | T-010 | G0→G1 串行桥 |
| T-012 | 视频运动分析与时间压缩 | pipeline | DONE | T-008 | G1，T-008 之后 |
| T-009 | 参数收口与 Ollama 生命周期 | pipeline | DONE | 无 | G0，与 T-006 并行 |
| T-006 | 一键安装与启动 | backend | DONE | 无 | G0，与 T-009 并行 |
| T-011 | 压缩时间轴 Render 烧录与媒体校验 | pipeline | DONE | T-012 | G1 |
| T-004 | 统一 Pipeline Runner | backend | DONE | T-011 | G1 |
| T-003 | Web API 与任务状态 | backend | DONE | T-004 | G2，与 T-005 并行 |
| T-005 | 前端操作界面 | frontend | DONE | T-004；按冻结 API 契约开发 | G2，与 T-003 并行 |
| T-007 | 新 Runner 验收与真实回归 | verify | DONE | T-003、T-005、T-006、T-009 | G3 |
| T-013 | 音色管理 API（上传/列表 kind/删除） | backend | DONE | 无 | P2-B，与 T-015 并行 |
| T-015 | 历史任务 API（列表/终态删除） | backend | DONE | 无 | P2-B，与 T-013 并行 |
| T-014 | Runner 零样本音色接线（--prompt-wav） | backend | DONE | T-013、T-015 | P2-B 收口 |
| T-016 | 前端音色管理 | frontend | DONE | T-013（联调）；按冻结契约开发 | P2-F 串行首卡 |
| T-017 | 前端历史列表与刷新恢复 | frontend | DONE | T-016；T-015（联调） | P2-F 串行 |
| T-018 | 前端进度呈现与 demo 刷新 | frontend | DONE | T-017 | P2-F 串行 |
| T-021 | 前端多视图信息架构 | frontend | DONE | T-018 | P2-F 串行 |
| T-023 | 长字幕对话区 | frontend | DONE | T-021 | P2-F 串行，先于 T-020 |
| T-024 | demo 独立站 | frontend | DONE | T-018、T-021 | P2-F 串行，先于 T-020 |
| T-020 | 前端布局骨架与视觉重做 | frontend | DONE | T-023、T-024 | P2-F 布局与视觉重做 |
| T-022 | intra 停顿硬零拼接与误插入修复 | pipeline | DONE | 无 | P2-A，bug 优先 |
| T-019 | Phase 2 收口验收（含多视图/长字幕/demo 视觉/音频伪影回归） | verify | DONE | T-014、T-018、T-021、T-023、T-024、T-020、T-022 | P2-V |
| T-025 | 字幕密度与显示时长硬门 | pipeline | DONE | T-012；Phase 2 收口后独立串行 | POST-P2 已收口 |
| T-026 | TTS 峰值重试保守策略（0.95/1 次） | pipeline | DONE | T-008、T-025；实现→verify→Lead 串行 | POST-P2 已收口 |
| T-027 | 完整语义单元翻译与确定性回映射 | pipeline | DONE | T-010、T-008、T-026 DONE 基线；本链首卡 | POST-P2 交付链 1，已收口 |
| T-028 | Electron 桌面壳与每用户安装 | frontend + backend | TODO | T-027；既有 T-003/T-005 基线 | POST-P2 交付链 2，串行 |
| T-029 | 无 uv ResourceManager 与用户数据分层 | backend | TODO | T-028；实现→verify→默认迁移串行 | POST-P2 交付链 3，串行 |
| T-030 | 语义单元数字多重集与字面锚顺序门 | pipeline | TODO | T-027 DONE 基线；本链首卡 | POST-P2 修复链 1，先于 T-031 |
| T-031 | TTS 单元最短 0.8s（复用字幕门键） | pipeline | TODO | T-030；T-025 DONE 基线 | POST-P2 修复链 2，串行 |
| T-032 | 启动 reconcile 与孤儿 cancelling 删除 | backend | TODO | T-003/T-004/T-015 DONE 基线 | POST-P2 修复链 3，与 T-030/T-031 并行 |
| T-033 | 翻译数字告警语义与行宽预算切分 | pipeline | DONE | T-030；T-027 DONE 基线 | POST-P2 修复链 4，T-030 之后串行 |
| T-034 | 首次使用向导与进入前环境自检 | frontend + backend | DONE（待人工：真实 26G 首次安装与 onboarding 写入） | T-028；T-035 载荷定案 | 桌面交付链，T-035 之前 |
| T-035 | 内置瘦运行时打包与首次引导安装 | frontend + backend | DONE（待人工项未执行：26G 首次安装、分盘、卸载保留、8GB 串行 smoke） | T-034 收口；T-028 基线；T-029 manifest/下载器口径 | 桌面交付链，T-036 之前 |
| T-036 | 安装态运行时解析与流水线模型目录接线 | backend + frontend | DONE（待人工：源码树 30s 冒烟） | T-035；T-034 DONE 基线 | 桌面交付链末位，T-035 之后串行 |
| T-037 | 向导②放行规则与运行时目录可选 | frontend + backend | TODO（部分章节被 T-039/T-040/T-041/T-043 取代；②放行规则保留） | T-034/T-035/T-036 | 安装态链前置，只保留 ②/③ 门禁语义 |
| T-044 | pip 构建确定性修复与失败文案 | backend + frontend | DONE（待人工：干净 venv 真实构建、打包产物核对） | 无 | 安装态链最前，解除首装阻塞 |
| T-039 | 运行时与模型根改落安装目录 | frontend + backend | DONE（待人工：真实安装盘落位） | T-044 | 安装态链 2 |
| T-038 | 安装目录 ACL（runtime/models 可写） | frontend | DONE（待人工：标准用户真实安装写探针） | T-039 | 安装态链 3 |
| T-040 | 安装态解析与向导①语义 | frontend | DONE（待人工：CDP 6 项与真机安装态） | T-038、T-039 | 安装态链 4，与 T-041 并行 |
| T-041 | 品牌与 appId（DubStudio） | frontend | DONE（待人工：真实打包启动与新旧并存） | T-040 | 安装态链 4，与 T-040 并行 |
| T-042 | 升级/卸载保留 runtime、models 与写路径审计 | frontend + backend | DONE（待人工：真实安装→卸载→重装复用） | T-040、T-041 | 安装态链 5 |
| T-043 | 安装态端到端重装与验收 | verify | DONE（自动化；人工待办 7 项未执行） | T-038～T-042、T-044 | 安装态链末位 |

## 调度契约

- 主链：**T-010 → T-008 → T-012 → T-011 → T-004 → T-003 ∥ T-005 → T-007**。
- **G0**：T-010 最先；T-009/T-006 为可并行工作流。T-008 必须等待 T-010。
- **G1**：T-012 → T-011 → T-004；**G2**：T-003 与 T-005 并行，T-005 不等待 T-003 实现完成；**G3**：T-007 汇总真实回归。
- `pipeline/` 同目录卡（T-010、T-008、T-012、T-009、T-011）即使属于逻辑并行组，也由调度串行派发，避免写冲突。
- 所有实现卡的新增/修改验收测试由 verify 在 `tests/` 补；实现 agent 禁止写 `tests/`。verify 的测试落地依赖对应实现卡完成。
- T-007 必须使用新 Runner 和真实新管线生成真实产物，禁止复用旧手工产物。

## Phase 2 调度契约（Lead 批准）

- **backend**：T-013 ∥ T-015 → T-014。T-013/T-015 逻辑并行（改动文件不重叠：voices vs jobs）；若需触碰共享文件（如 `server/app.py`）由调度串行派发。T-014 等两者完成。
- **frontend**：T-016 → T-017 → T-018 → T-021 → T-023 → T-024 → T-020 串行。T-021 三视图已获准作为基线；T-023 长字幕功能与 T-024 独立静态 demo 已 DONE；T-020 已由独立 reviewer PASS 并改 DONE，收口仅限布局骨架与视觉重做，不得自行扩展视图或路由。前端按冻结 API 契约开发（T-005 先例），联调依赖对应 backend 卡。
- **audio bug 优先**：T-022 已由 Lead 试听通过；正式自动回归留 T-019。实现证据为 `workspace/t014_intra/t022_ab/`。
- **verify**：T-019 已 DONE（Lead 最终 PASS），依赖 T-014、T-018、T-021、T-023、T-024、T-020、T-022 均已完成；含两层停顿 clamp、多视图导航/深链接/刷新、长字幕 5000 cue 与交互、demo 网络隔离/独立构建、1440×1000/390×844 三视图与 demo 视觉布局验收及音频硬零拼接回归。
- **单元内停顿（方案 a）**：两层目标措辞冻结于 SPEC §6 / DESIGN §5.6；intra 后处理安全修复归 T-022，不恢复 `collapse_long_silences`，测试由 verify 在 T-019 补。
- 同目录写冲突规则沿用：实现卡新增/修改验收测试一律由 verify 在 `tests/` 补，实现 agent 禁写 `tests/`。

## POST-P2 独立任务链

- **T-025（DONE）**：Phase 2 已闭合后独立执行，不重开 Phase 2 卡；pipeline 只改 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`。
- **串行依赖**：T-012（既有 Compress 基线）→ T-025 实现 → verify 在 `tests/pipeline/test_subtitle_density_gate.py` 正式验收，三步均已完成；实现 agent 禁写 `tests/`。
- **硬门**：英文每行≤42、中文每行≤20、各≤2 行、每条≥0.8s；失败必须 `CompressError`/`SUBTITLE_GATE_FAILED`/`compress_failed`，保留 `subtitle_gate_failure.json`，不得发布超限 SRT。
- **状态**：Lead 已最终确认 T-025 改 DONE。最终证据为 limits/unicode **49 passed**、pairing/invariants **5 passed**、failure/CLI **10 passed**、Runner **1 test OK**、压缩回归 **9 passed**、`tests/web/` **13 passed**、server Runner/API unittest **21 OK**、全量 **695 passed / 30 skipped**；30 秒真实样片 **Compress→Render PASS**。本次收口只改 `docs/`，未改业务代码、环境或 lock，未提交 git。
- **T-026（DONE，Lead 最终 PASS）**：T-008 自然 TTS 基线与 T-025 收口后独立串行；pipeline 只改 `pipeline/config.yaml` 的 `stage2_dub.peak_fix_threshold/peak_fix_retries` 及 `pipeline/subtitle_to_audio.py` 必要读取/校验。阈值 **0.85→0.95**、每单元最大重试 **2→1**，`peak_target=0.7`、最低峰值 take、全片一次归一、完整语义单元自然 TTS、8GB GPU 串行与 VAD/TTS 显式卸载不变。
- **T-026 串行收口（已完成）**：T-026 pipeline 实现 → verify 在 `tests/` 正式边界/无回归验收 → 新 Runner 真实新管线 smoke → Lead 试听确认；跑模型步骤未并行，Lead 试听 PASS 后标 DONE。最终证据：全量 **758 passed / 30 skipped**（skip 不计通过）；新 Runner 真实 run `tests/.real_t007/20261129T081521-26566978`，job `20261129161522-aa4bc421`；最终峰值约 **0.7**、重试 **0**，GPU allocated **3482353152→25559040**；样片未触发 >0.95，边界由自动测试覆盖；Lead 本次真实 smoke 音频试听 **PASS（音频通过）**。API unittest 因环境缺 `httpx` 记 **INCONCLUSIVE**。本次只改 `docs/`，未改业务代码、环境或 lock，未提交 git。详见 `docs/tasks/T-026-tts-peak-retry-policy.md`。

## POST-P2 桌面与翻译交付链（本轮 Lead 批准）

- **串行顺序**：T-027 → T-028 → T-029。每卡完成后先由 verify 在 `tests/` 正式验收，再进入下一卡；真实模型、安装包和桌面 smoke 不得并行。T-027 是翻译正确性 bug 首卡。
- **T-027（DONE，Lead 最终 PASS）**：实现归 `pipeline/asr/`，backend 仅 `server/` 必要接线；完整单元字段、token/cue 不重不漏、数字/术语硬门、缺译/超预算/不可映射受控失败，禁止逐 cue 补救。Stage1/TTS/Compress/Render 不重开。Lead 确认“翻译通过了”。
- **T-027 收口证据（2026-11-29）**：全量 **830 passed / 30 skipped（skip 不计通过）/ 6 subtests passed**；新真实 run `tests/.real_t007/20261129T102359-522fd82f`，job `20261129182400-13569d2e`；smoke30 第 **6–8 条完整语义、数字、YouTube 归属正确**，**六阶段、四产物齐全**。本次只改 `docs/`，未改业务代码、环境或 lock，未提交 git。
- **T-028（TODO）**：frontend 只写 `web/desktop/` 并复用 `web/dist`；backend 只写 `server/` 同源托管/健康/令牌/sidecar 接线；pipeline 不改算法。验证随机本地端口+令牌、`/api/health`、SSE/Range/1 GiB 上传、进程树退出清理、每用户安装和可选数据目录。
- **T-029（TODO）**：backend 在 `server/` 实现无 uv ResourceManager；pipeline 仅必要路径/配置。~~安装目录只读，用户数据分 runtime/双 venv/FFmpeg/models/jobs/voices/cache/logs~~〔2026-12-02 取代：仅安装目录 `runtime\`、`models\` 可写且两目录与代码并列；数据目录只留 jobs/voices/settings，见安装态收口链〕；内嵌 Python+venv/pip+固定 requirements/wheelhouse，NVIDIA 8GB/CUDA 选轮，manifest/镜像/`.part` 续传/按工作流模型下载，Ollama 外部。
- **迁移门**：T-029 验证通过前保留 `setup_and_start.bat`、uv 环境和现有 venv，不删除、不改写；通过后才允许默认启动/安装迁移。旧 uv 文件/venv 的物理清理不在本卡授权范围。
- **参考边界**：YouDub-Desktop 仅借鉴环境/进程分层，不复制代码或视觉。T-027 已 DONE；T-028/T-029 保持 TODO，各自收口证据齐全前不得标 DONE。

## 历史卡

### T-001 30 秒真实链路 smoke

- 状态：DONE
- 验收：从已有视频截取 30 秒，完成 ASR→翻译→TTS→FFmpeg 合成，检查音视频时长与非静音音频。
- 证据：`workspace/smoke30/output/smoke30_dubbed.mp4`；详见 `docs/tasks/T-001-smoke30.md`。

### T-002 路径与文档契约

- 状态：DONE
- 验收：代码、测试、环境、模型、音色迁移到约定目录；建立 MAP/SPEC/DESIGN/TASKS/ISSUES 渐进式文档。

## 当前卡验收摘要

### T-010 Stage1 语义切分与缩短
修复 I-04～I-07：保留标点、prompt 防吞句、读取 survey；缩短保术语/数字/限定条件。完整语义单元基础保留，unit_id 与英文汇集由 T-008 manifest 产出，本卡原文不改；卡内旧“超槽后重合成”表述已删除（全局废弃条款）。

### T-008 完整单元自然 TTS 与 VAD/TTS 卸载
重开原 DONE 卡，现已完成。按完整单元自然合成主音频，产出自然中文 WAV/SRT、单元 manifest（`unit_id` 形如 `unit_0001`…）与 `vad_intervals.json`；单元间停顿写入主音频（T-012 不叠加）；保留峰值 0.7、VAD/TTS 卸载和禁截断，废弃塞槽前提；生产入口已移除 `plan_fit_slot`/`time_stretch`/`fit_clip` 及 librosa 时间拉伸。**Phase 2 措辞更新**：单元间停顿 = clamp(源间隙×0.40, 0.30s, 1.20s)（已实现，`stage2_dub.unit_pause_*`）；单元内（源 cue 边界处）停顿 = clamp(源静音×0.40, 0.15s, 1.20s)（方案 a，取代 `collapse_long_silences` 一刀压 150ms）；硬零拼接与误插入的后处理安全修复归 T-022。

### T-012 视频运动分析与时间压缩
新建 `pipeline/stage3_compress.py` 与 `stage3_compress` 配置段；CPU 运动分析生成连续压缩图、无声压缩片、最终 WAV 和最终时间轴中/双语 SRT，压缩独占时间轴。停顿归属：单元间/单元内停顿均归 T-008 主音频，本卡仅补运动限速超额静音；零源自然间隙以冻结帧（末帧 tpad clone）承载；显示级再切分产出英中成对 sub-cue，单元 span 与时间轴不变。

### T-009 参数收口与 Ollama 生命周期
负责所属范围数值配置与 `keep_alive=0`；不得修改 `pipeline/config.yaml:38-46`。详见任务卡。

### T-006 一键安装与启动
一行命令覆盖双 venv、前端依赖安装与启动、TTS 锁文件、模型/Ollama 检查；FFmpeg 只检查。脚本只落 `server/`。注：`setup_and_start.bat` 一行命令端到端实测 INCONCLUSIVE，记为 Lead-owned 部署验收项 deferred（Phase 4），不阻塞本卡 DONE；环境与检查类测试通过。

### T-011 压缩时间轴 Render 烧录与媒体校验
重开原 DONE 卡。Render 仅按压缩图 mux 无声压缩片、最终 WAV 与 retimed 双语烧录字幕；删除 `apad` 静音补足，校验成片视频/音频/容器/最终 WAV 与压缩图终点两两差≤1 输出帧，不比较源时长。

### T-004 统一 Pipeline Runner
内存 FIFO、job.json/events.jsonl、阶段原子幂等、自然 TTS→compress→render 编排（阶段序 asr/survey/stage1/tts/compress/render）、SSE 事件源和取消；删除超槽回退。实测：Windows 进程树取消 PASS，SSE 终态 payload 与 GET 一致。

### T-003 Web API 与任务状态
按 DESIGN §7 冻结路径与字段实现上传（仅 .mp4、1 GiB=1073741824 上限、超限 400 `upload_too_large`、磁盘预检 507）、查询、取消、音色、SSE 和白名单产物文件服务；API 不载模型。SSE payload 结构不变，stage 枚举增加 `compress`。实测：SSE 终态 payload == GET。

### T-005 前端操作界面
实现上传→音色→SSE（含 compress 阶段展示）→预览→下载及失败/取消，隔离 api/demo client 与命名空间；API payload 不变。上传校验含仅 .mp4 与 1 GiB 上限提示（超限不发请求）。实测：浏览器四类产物下载均 200。

### T-007 新 Runner 验收与真实回归
补齐自动化并由新 Runner 对真实新管线 smoke；验证压缩映射、运动限速、裁切边界、无 CUDA、最终时间轴、抽帧字幕、质量红线和旧产物隔离。证据：全量 `python -m pytest -q` **612 passed / 9 skipped**；真实 smoke job `20261128120801-edf8773f`（新 Runner 真实新管线）；最终 WAV/成片视频音频/容器三时长两两差 **0.009s ≤ 0.04s**（25fps 1 帧）；显存 **4905→44MiB**（用后卸载）；SSE 终态==GET；Windows 进程树取消 PASS；浏览器四类下载 200。`.bat` 一行命令 INCONCLUSIVE（Lead-owned 部署 deferred，见 T-006）。

## Phase 2 卡验收摘要

### T-013 音色管理 API
DONE：POST /api/voices（.wav/20MiB/3–30s/文本≤500/名称≤40/201）、GET 增 `kind`（builtin|uploaded）、DELETE 仅上传音色；`queued/running/cancelling` 任务占用时 409 `voice_in_use` 且目录保留，内置 409 `voice_not_deletable`，不存在 404；存储 `resource/voices/`；其余删除约束不变。证据：现有 `server/.venv` unittest 指定三模块合计 20 tests OK。详见 `docs/tasks/T-013-voices-api.md`。

### T-015 历史任务 API
DONE：GET /api/jobs 列表（§7.2 同构、id 降序）；DELETE /api/jobs/{id} 仅终态，queued/running/cancelling 均 409 `job_not_deletable`；删除移除作业目录。证据：现有 `server/.venv` unittest 指定三模块合计 20 tests OK。详见 `docs/tasks/T-015-jobs-history-api.md`。

### T-014 Runner 零样本音色接线
DONE：上传音色任务 TTS 命令传 `--prompt-wav resource/voices/{id}/prompt.wav`（.lab 同目录），内置维持 `--voice`；创建任务校验 voice_id 已知；`pipeline/` 零改动。证据：API 接线测试纳入 20 tests OK；上传音色真实 zero-shot smoke PASS，时长差 0.007s、烧录可见。详见 `docs/tasks/T-014-runner-voice-wiring.md`。

### T-016 前端音色管理
DONE：上传/列表（kind 徽标）/删除交互，前端预校验超限不发请求，删除需确认、内置不可删。证据：`tests/web/` 13 passed；真实 Chrome 17/17 PASS。详见 `docs/tasks/T-016-frontend-voices.md`。

### T-017 前端历史列表与刷新恢复
DONE：历史列表+恢复查看+终态删除；localStorage `studyhack.last_job_id` + SSE 全量回放刷新恢复。证据：`tests/web/` 13 passed；真实 Chrome 17/17 PASS。详见 `docs/tasks/T-017-frontend-history-restore.md`。

### T-018 前端进度呈现与 demo 刷新
DONE：六阶段、状态与阶段轨保留；百分比可仅用于进度条宽度与 ARIA 值/文本，不强制重复可见数字，无障碍语义不变；demo 命名空间样片/只读 job 刷新；仅前端，不改 API/数据流。证据：`tests/web/` 13 passed；真实 Chrome 17/17 PASS。详见 `docs/tasks/T-018-frontend-progress-demo.md`。

### T-021 前端多视图信息架构
DONE：工作台/任务库/任务详情三视图获 Lead 批准作为后续精修基线；支持深链接、前进/后退与刷新恢复，禁止单页长滚动/卡片堆叠。证据：frontend 真实 Chrome 两轮截图（`workspace/ui_shots/layout_before_desktop.png`、`layout_after_desktop.png`、`layout_after_mobile.png`、`layout_after_failure.png` 及 `t021_*`）与 typecheck/build 通过；正式 `tests/web/` 留 T-019。详见 `docs/tasks/T-021-frontend-multiview-ia.md`。

### T-023 长字幕对话区
DONE：独立限高 `clamp(240px, 48dvh, 560px)` 滚动区；5000 cue、全文搜索、命中/当前 cue 双重高亮、点击定位媒体、滚动暂停跟随/回当前、区域内 ↑↓/Enter/`/`/Esc、刷新恢复 query/cue/follow 功能验收通过。视觉细节归 T-020；不虚拟化、不改 API、不加依赖。详见 `docs/tasks/T-023-long-subtitle-conversation.md`。

### T-024 demo 独立站
DONE：同包双入口、独立壳与 `/demo/`；一次构建产出真实 `dist/` 与静态 `dist/demo/`，demo 相对资源、零 API、无运行时开关，真实端无 demo 入口，backend 零配合；独立静态 demo 已落地，边界与零 API 实测通过。视觉精修归 T-020。详见 `docs/tasks/T-024-demo-site.md`。

### T-020 前端布局骨架与视觉重做
DONE：独立 reviewer PASS 收口。真实 production 截图 `web/screenshots/t020-bottom-balance/production/1440x1000.png` 与 `390x844.png` 验证桌面共同顶边/底边平衡、移动端单栏；当前实现为 `web/src/styles.css:518` 下载区 `align-self: end`。demo 截图不作为 production 证据。允许 JSX/CSS 重排、去外层卡、状态密度、响应式导航、单一滚动 owner、字幕双栏与双重高亮；正式自动回归仍留 T-019。详见 `docs/tasks/T-020-frontend-visual-polish.md`。

### T-022 intra 停顿硬零拼接与误插入修复
DONE：Lead 试听通过；仅在真实低能量静音且 source_gap>0 时插入，两侧低能量落点，5–10ms 交叉淡化或低电平底噪，A/B 证据位于 `workspace/t014_intra/t022_ab/`；正式自动回归留 T-019。详见 `docs/tasks/T-022-intra-pause-artifact-fix.md`。

### T-019 Phase 2 收口验收
DONE（Lead 最终 PASS）：全量 pytest 使用现有 `server/asr/.venv/Scripts/python.exe`，**637 passed / 30 skipped**；30 个 API skip 不计通过，由现有 `server/.venv/Scripts/python.exe -m unittest` 的指定三模块 **20 tests OK** 补齐。FIFO 专项连续 **10 轮 PASS**、诊断回归 **4 passed**；pause/intra **16 passed**；`tests/web/` **13 passed**；真实 Chrome **17/17 PASS**；上传音色真实 zero-shot smoke **PASS**，时长差 **0.007s**、烧录可见。已记录失败/取消立即报错、超时快照、失败 tmp 保留，未延长超时。临时双环境口径保留，`uv` 移除 deferred 给 Lead；未改业务代码/环境/lock。T-025 是后续独立批准任务，不改变 T-019 的 DONE 历史。详见 `docs/tasks/T-019-phase2-verify.md`。

### T-025 字幕密度与显示时长硬门
DONE（Lead 最终确认）：T-012 的显示级可读性软目标已升级为 Compress 硬门。英文每行≤42、中文每行≤20、各≤2 行、每条≥0.8s；只在冻结 unit span 内调整换行/成对 sub-cue/显示时间，音频、`compress_map`、unit span、总时长不变；超限或时间轴不可满足时明确失败并保留输入/原因审计，禁止静默保留。实现仅 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`，正式测试仅 `tests/`。最终证据：limits/unicode **49 passed**、pairing/invariants **5 passed**、failure/CLI **10 passed**、Runner **1 test OK**、压缩回归 **9 passed**、`tests/web/` **13 passed**、server Runner/API unittest **21 OK**、全量 **695 passed / 30 skipped**；30 秒真实样片 **Compress→Render PASS**。本次只改 `docs/`，未改业务代码、环境或 lock，未提交 git。详见 `docs/tasks/T-025-subtitle-density-gate.md`。

### T-026 TTS 峰值重试保守策略
DONE（2026-11-29 Lead 最终 PASS）：`stage2_dub.peak_fix_threshold` 0.85→0.95、`peak_fix_retries` 2→1；peak≤0.95 不重试，peak>0.95 恰好重试 1 次，每单元总合成≤2 且保留最低峰值 take。最终目标峰值 0.7、拼接后全片一次归一、完整语义单元自然 TTS、8GB GPU 串行与 VAD/TTS 显式卸载不变。实现仅 `pipeline/config.yaml` 对应两个参数及 `pipeline/subtitle_to_audio.py` 必要读取/校验；verify 在 `tests/` 完成边界、配置与无回归验收，新 Runner 真实 smoke 与 Lead 音频试听均通过。最终证据：全量 **758 passed / 30 skipped**（skip 不计通过）；真实 run `tests/.real_t007/20261129T081521-26566978`，job `20261129161522-aa4bc421`；最终峰值约 **0.7**、重试 **0**，GPU allocated **3482353152→25559040**；样片未触发 >0.95，边界由自动测试覆盖；Lead 试听 **PASS（音频通过）**。API unittest 因环境缺 `httpx` 记 **INCONCLUSIVE**。本次只改 `docs/`，未改业务代码、环境或 lock，未提交 git。详见 `docs/tasks/T-026-tts-peak-retry-policy.md`。

### T-027 完整语义单元翻译与确定性回映射
DONE（2026-11-29 Lead 最终 PASS，确认“翻译通过了”）：翻译前构建 `unit_id/word_span/source_cue_ids/en_text` 完整单元，整单元进出 LLM，译后确定性回映射；token/cue 不重不漏，数字/术语硬门，缺译/超预算/不可映射受控失败，禁止逐 cue 补救。实现归 `pipeline/asr/`，backend 仅必要接线，Stage1/TTS/Compress/Render 不重开。最终证据：全量 **830 passed / 30 skipped（skip 不计通过）/ 6 subtests passed**；真实 run `tests/.real_t007/20261129T102359-522fd82f`，job `20261129182400-13569d2e`；smoke30 第 **6–8 条完整语义、数字、YouTube 归属正确**，**六阶段、四产物齐全**。本次只改 `docs/`，未改业务代码、环境或 lock，未提交 git。详见 `docs/tasks/T-027-translation-semantic-units.md`。

### T-028 Electron 桌面壳与每用户安装
TODO：Electron 壳放 `web/desktop/`，复用 `web/dist`；FastAPI 同源托管、随机本地端口+令牌、`/api/health`、Python sidecar 进程树退出清理；验证 SSE/Range/1 GiB 上传、每用户安装与可选数据目录。frontend 只写 `web/`，backend 只写 `server/`，pipeline 不改算法。

### T-029 无 uv ResourceManager 与用户数据分层
TODO：backend 在 `server/` 实现只读安装目录外的 base runtime、ASR/TTS venv、FFmpeg、models、jobs/voices/cache/logs；内嵌 Python+venv/pip+固定 requirements/wheelhouse，NVIDIA 8GB/CUDA 选轮，manifest revision/文件/大小/SHA256、镜像、`.part` 续传、按工作流模型下载，Ollama 外部。旧 uv 启动路径与现有 venv 保留至 verify 通过后再迁移，pipeline 仅必要路径/配置。

## POST-P2 修复链（2026-11-30 Lead 批准）

- **派单顺序**：T-030 → T-031 串行（翻译门先于 TTS 下限）；T-032 与两者并行（仅 `server/`）。每卡实现后由 verify 在 `tests/` 正式验收；实现 agent 禁写 `tests/`，三卡各自单文件改动。
- **T-030（TODO）**：只改 `pipeline/asr/pipeline/semantic_units.py`；数字门改多重集 `(value,count)`、彻底放弃顺序核对，术语/字面锚保留严格源序与次数，数字锚仅确定性提示不单独造成乱序失败；整句单元、有限重试、失败语义、禁 per-cue 回退不变；不 bump `SEMANTIC_SCHEMA_VERSION`；`numeric_occurrences` 不进 `contract_fingerprint` 现状保留。详见 `docs/tasks/T-030-semantic-number-multiset.md`。
- **T-031（TODO）**：只改 `pipeline/subtitle_to_audio.py`；单元自然音频 < `stage3_compress.subtitle_gate.min_duration_seconds`（0.8）时尾部补低电平/淡化静音至下限并计入 `natural_duration`/`natural_samples`；不新增第二份 0.8、不碰字幕门与 799/800ms 测试、禁硬零/拉伸/截断/改文本。详见 `docs/tasks/T-031-tts-min-unit-duration.md`。
- **T-032（TODO）**：只改 `server/runner/runner.py`；启动 reconcile 对 `cancelling` 判定活跃（PID + 命令行任务/runner 标记 + 启动时间合理，防 PID 复用），真活跃保持 `cancelling` 并 409、不杀进程，不活跃落 `cancelled`；reconcile 只写 `job.json`/`events.jsonl`，不动目录与产物；状态枚举保持 6 值不加 `interrupted`；删除仅对确认无活动 runner/子进程的 `cancelling` 放行，`queued/running` 仍 409。关联 ISSUES 2026-11-30 死机记录。详见 `docs/tasks/T-032-startup-reconcile-cancelling.md`。

## 安装态收口链（2026-12-02 Lead 批准）

- **派单顺序（唯一）**：T-044（DONE）→ T-039（DONE）→ T-038（DONE）→ T-040 ∥ T-041（均 DONE）→ T-042（DONE）→ T-043（DONE（自动化；人工待办））。T-039 先定落点、T-038 再授权限；T-040/T-041 改动文件不重叠可并行；T-042 依赖 ACL/落点/品牌全部定稿；T-043 为链末门禁，前序未 DONE 不得开始。每卡实现后由 verify 在 `tests/` 正式验收，实现 agent 禁写 `tests/`，跑模型/26G 首装/30s smoke 不得并行且归 Lead 手跑。
- **T-044（DONE，待人工两项）**：只改 `server/runtime_bootstrap.py`（`_pip` 注入 `--constraint`、`_tail` 头尾保留）、新增 `server/runtime_constraints.txt`（`setuptools<81`）、`web/desktop/setup/index.html:151,212` 文案；修复 `openai-whisper==20231117` 隔离构建拉 `setuptools>=81` 崩溃与 400 字符 tail 截断导致包名不可见；不改 requirements pin/镜像/重试。自动证据 `tests/server/test_t044_pip_constraint.py` **9 passed**；干净 venv 真实构建与打包产物核对仍为人工待办。详见 `docs/tasks/T-044-pip-build-determinism.md`。
- **T-039（DONE，待人工一项）**：`runtime` 与 `models` 并列落 `<安装目录>`；安装器创建两目录；`runtime_bootstrap` 增 `--models-dir`、plan 增 `models_root`/`models_root_source`、模型步骤 `writes="models_root"`（音色目标仍在 data_directory）；默认运行时根仅作开发/CLI 缺省。自动证据 `tests/server/test_t039_bootstrap_paths.py` **7 passed**、`tests/web/verify_t039_layout.ps1` **9 项 PASS**；真实安装盘落位为人工待办。详见 `docs/tasks/T-039-install-layout-runtime-models.md`。
- **T-038（DONE，待人工一项）**：只改 `web/desktop/installer.nsh`；`$INSTDIR` 对 Users 只 `(RX)`，仅 `runtime\`、`models\` 追加 `(OI)(CI)(M)`；安装/升级幂等，失败即 Abort；不提升权限、不放开 `resources/`。自动证据 `tests/web/verify_t038_install_acl.ps1` **25 项 PASS**（原 23 项为粗粒度合并判据，本轮拆出“禁整树 RMDir”“RMDir 目标不得落入 runtime/models”“白名单仅 resources/locales”三条更细判据后计 25 项，属计数口径修正、非放宽或新增通过）；标准用户真实安装写探针为人工待办。详见 `docs/tasks/T-038-install-dir-acl.md`。
- **T-040（DONE，待人工两项，含验收后修复）**：`runtime.ts` 唯一 `resolvePaths`，安装态固定 `<exeDir>\runtime`/`<exeDir>\models` 且忽略 env，开发态 env/legacy_default；① 只读、旧数据仅只读提示；自动证据 `tests/server/test_t040_path_resolution.py` **20 passed**、`tests/web/verify_t040_wizard_step1.ps1` 静态 **32 项 PASS**，CDP **6 项**与真机安装态为人工待办；卡内“backend 零改动”已被验收后 P1/P2 修复推翻，偏差与证据见卡内“验收后修复”。详见 `docs/tasks/T-040-runtime-resolution-wizard-step1.md`。
- **T-041（DONE，待人工一项）**：`appId=com.dubstudio.desktop`、`productName` 与可见品牌统一 DubStudio；`userData` 随品牌固定 `%APPDATA%\DubStudio`，旧 `%APPDATA%\studyHack` 不读取、不迁移、可手工删除，升级用户首次启动重新走向导；`studyhack:*` 通道、`studyHackDesktop` bridge、`STUDYHACK_*` env、`studyhack.last_job_id` 零改动。自动证据 `tests/web/test_t041_identifiers.py` **6 passed**、`tests/web/verify_t041_brand.ps1` **39 项 PASS**；真实打包启动与新旧并存为人工待办。`STUDYHACK_` 基线 122 口径已修正为“源码 68 + release 旧产物 54”。详见 `docs/tasks/T-041-brand-appid.md`。
- **T-042（DONE，待人工一项）**：`customRemoveFiles` 白名单卸载只删代码载荷、保留 `runtime\`/`models\`；升级不重置；`--cache-dir <runtime>/cache/pip`；误写代码区受控失败 `install_dir_readonly`。自动证据 `tests/server/test_t042_write_paths.py` **13 passed**、`tests/web/verify_t042_uninstall_keep.ps1` **14 项 PASS**；真实安装→卸载→重装复用为人工待办。详见 `docs/tasks/T-042-upgrade-uninstall-retention.md`。
- **T-043（DONE（自动化；人工待办））**：verify 编排 ACL→①→②→③→30s smoke→卸载保留→重装复用→旧版并存的端到端门禁；自动化用临时目录与 junction，真实 26G/GPU/成片为 Lead 人工项，未执行标“人工待办”不得计 PASS。复验事实：`tests/server/test_t043_consistency.py` **12 passed**；`tests/web/verify_t043_end_to_end.ps1` 编排 **RESULT=PASS**（7 项 MANUAL 未执行、build 默认 SKIP）；重打包 exit 0（242 秒），产物 `DubStudio-0.1.0-x64-setup.exe` 209.3 MiB（219,417,890 B），SHA256 `434983F4…008F`，载荷核验 **7 项 PASS**。T-038 脚本断言收窄后 25 项 PASS，T-043 编排不再误报 T-038。结论：**自动化 GO，人工待办**（26G 首装、①真机、③真实安装、30s smoke 四产物、卸载保留/重装复用、新旧并存、标准用户写探针共 7 项未执行）。遗留仅报告、不入契约、不改代码：旧 `release/studyHack-0.1.0-x64-setup.exe` 未删；exe CompanyName 仍 GitHub, Inc.（未设 company）；`create-icon.mjs` 日志文案旧名；9 个 `.git*` 元数据进载荷；`python/` 载荷含 16.6MB `__pycache__`（设计内）。详见 `docs/tasks/T-043-install-e2e-verify.md`。
- **回填时的全量回归（2026-12-02口径，自动部分）**：ASR venv 默认环境下 **1002–1003 passed**，另有 **4 条 fastapi 环境失败 + 1 次 Windows 文件锁抖动**；叠加 `PYTHONPATH=server/.venv/Lib/site-packages` 后 **1063 passed / 0 failed**；前端 `typecheck`/`build`/`desktop:compile`/`vitest` **5 tests** 全绿。结论 **GO（自动门禁）**，人工项见各卡。
- **T-037 处理**：②放行规则与 `checksGate` 分类、③完成后留在③重试、additive 通道保留；`runtime_directory` 三档解析与①运行时目录校验被 T-039/T-040 取代，`appId=com.studyhack.desktop` 冻结项被 T-041 取代，人工验收由 T-043 接管（见 T-037 卡内标注）。
- **链状态（复验后）**：T-044 → T-039 → T-038 → T-040 ∥ T-041 → T-042 → T-043 全部 DONE（自动部分）；链末 T-043 人工 7 项待 Lead 执行，未执行不计 PASS。链内自动门禁以 T-043 编排（`RESULT=PASS`）加各卡脚本为准，单卡通过不替代端到端结论。
