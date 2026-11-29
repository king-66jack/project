# 任务列表

> 冻结 2026-11-28，Lead 批准。状态：TODO / IN_PROGRESS / DONE / BLOCKED。详细契约见对应任务卡。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**
> **修订冻结 2026-11-28（Phase 2），Lead 批准：T-013～T-020 音色/历史/刷新恢复/体验与视觉精修。**
> **修订冻结 2026-11-28，Lead 批准：T-021 多视图信息架构与 T-022 intra 音频伪影修复。**
> **修订冻结 2026-11-28，Lead 批准：T-021/T-022 收口，新增长字幕对话区（T-023）与独立 demo 站（T-024）。**
> **本轮 Lead 批准：T-023/T-024 改 DONE，T-020 改为布局骨架与视觉重做，T-019 补 1440/390 视觉验收。**
> **本轮 Lead 最终 PASS：T-013/T-015/T-014/T-016/T-017/T-018/T-019 改 DONE；T-020 已 DONE，不改。Phase 2 任务链闭合，T-025 不纳入。**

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
DONE（Lead 最终 PASS）：全量 pytest 使用现有 `server/asr/.venv/Scripts/python.exe`，**637 passed / 30 skipped**；30 个 API skip 不计通过，由现有 `server/.venv/Scripts/python.exe -m unittest` 的指定三模块 **20 tests OK** 补齐。FIFO 专项连续 **10 轮 PASS**、诊断回归 **4 passed**；pause/intra **16 passed**；`tests/web/` **13 passed**；真实 Chrome **17/17 PASS**；上传音色真实 zero-shot smoke **PASS**，时长差 **0.007s**、烧录可见。已记录失败/取消立即报错、超时快照、失败 tmp 保留，未延长超时。临时双环境口径保留，`uv` 移除 deferred 给 Lead；未改业务代码/环境/lock，不纳入 T-025。详见 `docs/tasks/T-019-phase2-verify.md`。
