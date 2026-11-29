# 项目地图

> 新会话先读本文件，再按任务读取 SPEC/DESIGN/TASKS 的对应章节。路径以仓库根目录为基准。冻结 2026-11-28，Lead 批准。
> **修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。**
> **修订冻结 2026-11-28（Phase 2），Lead 批准：音色管理/历史任务/刷新恢复/两层停顿策略/前端视觉精修。**

## 当前形态与目标形态

Web/Runner/前端已建成并通过验收（T-003～T-012 DONE）。Phase 2 已收口（T-013～T-024 全部 DONE，含音色管理/历史任务/刷新恢复/体验与视觉精修、长字幕、独立 demo 与 intra 停顿安全修复）；T-020 已 DONE 不改，T-025 不纳入。本机单机、单用户 `localhost` 应用：React 单页 → FastAPI 单 worker → 内存 FIFO + `job.json` → 单线程 Runner → ASR/TTS 双 venv 子进程 → Compress → Render。无数据库，产物永久保留至用户自删（DELETE /api/jobs 仅终态）。

完整链路：视频上传 → 预处理/VAD → ASR → 强制对齐 → 文本映射 → 精修/仲裁 → Stage0 survey → Stage1 语义切分 → 切分/翻译 → 双语字幕 → **完整单元自然 TTS/峰值修复 → 视频运动分析与时间压缩（compress）** → **Render 双语烧录/mux** → 预览与下载。阶段序 asr/survey/stage1/tts/compress/render。C/A/B 塞槽、超槽回退、`apad` 静音补足及保源时长旧不变量废弃。详见 [SPEC](SPEC.md) §4–§7 与 [DESIGN](DESIGN.md) §1–§6。

## 目录

| 路径 | 职责 | 写权限 |
|---|---|---|
| `pipeline/asr/` | ASR、对齐、NLP、LLM 仲裁、切分、翻译主流程 | pipeline agent |
| `pipeline/` | Stage0/1、顶层编排、唯一生产 TTS、Compress 与 Render | pipeline agent |
| `server/` | FastAPI、单线程 Runner、安装启动脚本 | backend agent |
| `server/asr/` | ASR 独立 Python 3.12 环境与依赖 | backend agent |
| `server/tts/` | TTS 独立 Python 3.12 环境、CosyVoice、音色与锁文件 | backend agent |
| `web/` | React + TypeScript + Vite 单页前端 | frontend agent |
| `resource/jobs/` | 任务 input/work/output、job.json、events.jsonl，永久保留至用户自删（仅终态可删） | Runner 生成 |
| `resource/voices/` | 用户上传音色 prompt.wav/prompt.lab/voice.json（内置音色仍在 `server/tts/voice_*`） | API 生成（T-013） |
| `models/` | 本地 ASR/Aligner/TTS 模型 | 用户先重建环境 |
| `glossary/` | 术语表与 mined 产物 | pipeline 生成 |
| `refine/` | LLM 精修审计产物 | pipeline 生成 |
| `tests/` | 全部流水线、服务端、前端与回归验收测试 | verify agent |
| `docs/` | 冻结契约与任务卡 | architect agent |
| `docs/phase0/` | Phase 0 审计底稿，保留不改 | architect 只读保留 |

## 入口与关键命令

- ASR 全流程：`server/asr/.venv/Scripts/python.exe pipeline/asr/inference.py`。
- **实际批处理入口证据（F-09）**：`pipeline/run_tts.bat:15` 实调 `pipeline/subtitle_to_audio.py`，旧 MAP 的 `smart_dub.py` 声明已修正。
- **收敛后唯一生产 TTS 入口**：`server/tts/.venv/Scripts/python.exe pipeline/subtitle_to_audio.py`；负责完整单元自然中文 WAV/SRT、单元 manifest 与 `vad_intervals.json`。`pipeline/smart_dub.py` 仅作历史参考，不用于生产，C/A/B 塞槽策略废弃。
- **Compress 入口**：`pipeline/stage3_compress.py`；输入源视频、VAD 区间、Stage1 完整单元和 TTS 自然时长/manifest，输出连续压缩图、无声压缩片、最终 WAV 与最终时间轴中/双语 SRT；零源自然间隙以冻结帧承载，字幕做显示级再切分（英中成对 sub-cue，单元 span 不变）。配置位于 `pipeline/config.yaml` 的 `stage3_compress` 段。
- **Render 入口**：由新 Runner 在 Compress 后调用；仅按压缩图 mux 无声压缩片、最终 WAV 与 retimed 双语字幕并直接烧录英上中下，不再做时间压缩或静音补足。编码与验收见 [DESIGN](DESIGN.md) §6。
- 测试：由 verify 维护 `tests/`。本轮全量 pytest 使用 `server/asr/.venv/Scripts/python.exe -m pytest -q`；30 个 API skip 由现有 `server/.venv/Scripts/python.exe -m unittest` 指定三模块补齐，skip 不计通过。
- 历史 30 秒 smoke 证据：`workspace/smoke30/output/smoke30_dubbed.mp4`（仅历史）；T-007 已用新 Runner 真实新管线完成回归（job `20261128120801-edf8773f`），未复用旧手工产物。

## 阶段导航

| 阶段 | 输入 → 输出 | 契约 |
|---|---|---|
| ASR/Aligner | WAV → transcript、词级 JSON、VAD 区间 | 子进程串行、VAD/模型卸载；T-008 持久化 `vad_intervals.json` |
| Stage0 survey | ASR 源字幕/视频 → survey.json | Stage1 参数实测来源；阶段序在 ASR 之后 |
| Stage1 | 对齐文本 + survey → 完整语义单元/缩短文本 | 唯一改写 owner，保术语/数字/限定条件；unit_id/英文由 T-008 manifest 汇集 |
| Translate | 分段文本 → en/zh/bilingual SRT | Ollama `keep_alive=0` |
| TTS | 完整单元 + 源 SRT → 自然中文 WAV/SRT、manifest、VAD 区间 | 自然时长为主轴、峰值 0.7、禁截断，无塞槽；两层停顿见下 |
| Compress | 源视频 + VAD + 完整单元 + 自然时长/manifest → 压缩图、无声压缩片、最终 WAV、中/双语 SRT | 连续映射、运动限速、仅极长空白裁切、纯 CPU |
| Render | 无声压缩片 + 最终 WAV + retimed 双语 SRT → 烧录成片 | 仅烧录/mux；x264 CRF20/medium、AAC 48k/192k、最终时间轴/抽帧 |
| Web | 上传/音色（含上传管理）/SSE（含 compress）→ 预览与下载；历史列表与刷新恢复 | [DESIGN](DESIGN.md) §7–§8；payload 结构不变，voices 增 kind |

## 约束

- 8GB 显卡：VAD、ASR、Aligner、TTS 必须串行并显式释放；Compress 仅用 CPU ffmpeg/opencv，不加载 GPU 模型；API 不载模型。
- 配置分工：`pipeline/asr/config.yaml` 是 ASR 链数值参数唯一来源；`pipeline/config.yaml` 是顶层阶段配置，其中 `stage3_compress` 归 T-012，`stage4_render`（`:38-46`）烧录段归 T-011，T-009 禁碰 Render 段。
- 最终 WAV、成片视频、成片音频、容器与压缩图终点五终点一致，两两差≤1 输出帧（25fps 时 1 帧=0.04s）；不再比较源时长。
- 本机单用户、无数据库；上传仅 `.mp4`、上限 **1 GiB = 1073741824 字节**（Lead 定值），超限 400 `upload_too_large`；本机应用预检磁盘并提示不足（507）；默认音色 `voice_odette`。
- 音色上传（Phase 2）：仅 `.wav`、≤**20 MiB = 20971520 字节**、时长 **3–30s**、参考文本≤500 字、名称≤40 字、成功 201；`kind` 区分 builtin/uploaded；仅上传音色可删（内置 409）。任务删除仅终态，`queued/running/cancelling` 均 409 `job_not_deletable`。刷新恢复键 `studyhack.last_job_id` + SSE 全量回放。
- 两层停顿（T-008 主音频，Lead 批准）：**单元间 = clamp(源间隙×0.40, 0.30s, 1.20s)**（已实现，`stage2_dub.unit_pause_ratio/unit_pause_min_seconds/unit_pause_max_seconds`）；**单元内（源 cue 边界处）= clamp(源静音×0.40, 0.15s, 1.20s)**（方案 a，T-022 修复与 T-019 回归均 DONE，取代 `collapse_long_silences` 一刀压 150ms）。T-012 仅补运动限速超额静音，归属不变。
- 上传音色接线：Runner 传 `--prompt-wav resource/voices/{id}/prompt.wav`（.lab 同目录），`pipeline/` 零改动（T-014）。
- 前端视觉精修：T-016～T-018 与 T-020 均 DONE；T-020 统一全页面精修（frontend-design + Impeccable 两技能），不改功能契约/API/数据流，DESIGN §8 已同步。
- FFmpeg/FFprobe 只检查存在性；模型主路径为用户先重建环境，自动下载不作开发期功能。
- 公网部署由 Lead Phase 4 负责；用户自传音频克隆已纳入 Phase 2 当前范围（原后续扩展边界条款已被修订取代）。
- 写边界：pipeline=`pipeline/`，backend=`server/`，frontend=`web/`，verify=`tests/`，architect=`docs/`。
