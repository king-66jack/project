# 项目地图

> 新会话先读本文件，再按任务读取 SPEC/DESIGN/TASKS 的对应章节。路径以仓库根目录为基准。冻结 2026-11-28，Lead 批准。

## 当前形态与目标形态

当前仓库仍是脚本驱动流水线，Web/Runner/前端待建。冻结目标为本机单机、单用户 `localhost` 应用：React 单页 → FastAPI 单 worker → 内存 FIFO + `job.json` → 单线程 Runner → ASR/TTS 双 venv 子进程 → Render。无数据库，产物永久保留至用户自删。

完整链路：视频上传 → 预处理/VAD → ASR → 强制对齐 → 文本映射 → 精修/仲裁 → Stage0/Stage1 → 切分/翻译 → 双语字幕 → TTS/C-A-B/峰值修复 → **Render 双语烧录** → 预览与下载。详见 [SPEC](SPEC.md) §4–§7 与 [DESIGN](DESIGN.md) §1–§6。

## 目录

| 路径 | 职责 | 写权限 |
|---|---|---|
| `pipeline/asr/` | ASR、对齐、NLP、LLM 仲裁、切分、翻译主流程 | pipeline agent |
| `pipeline/` | Stage0/1、顶层编排、唯一生产 TTS 与 Render | pipeline agent |
| `server/` | FastAPI、单线程 Runner、安装启动脚本 | backend agent |
| `server/asr/` | ASR 独立 Python 3.12 环境与依赖 | backend agent |
| `server/tts/` | TTS 独立 Python 3.12 环境、CosyVoice、音色与锁文件 | backend agent |
| `web/` | React + TypeScript + Vite 单页前端（待建） | frontend agent |
| `resource/jobs/` | 任务 input/work/output、job.json、events.jsonl，永久保留 | Runner 生成 |
| `models/` | 本地 ASR/Aligner/TTS 模型 | 用户先重建环境 |
| `glossary/` | 术语表与 mined 产物 | pipeline 生成 |
| `refine/` | LLM 精修审计产物 | pipeline 生成 |
| `tests/` | 全部流水线、服务端、前端与回归验收测试 | verify agent |
| `docs/` | 冻结契约与任务卡 | architect agent |
| `docs/phase0/` | Phase 0 审计底稿，保留不改 | architect 只读保留 |

## 入口与关键命令

- ASR 全流程：`server/asr/.venv/Scripts/python.exe pipeline/asr/inference.py`。
- **实际批处理入口证据（F-09）**：`pipeline/run_tts.bat:15` 实调 `pipeline/subtitle_to_audio.py`，旧 MAP 的 `smart_dub.py` 声明已修正。
- **收敛后唯一生产 TTS 入口**：`server/tts/.venv/Scripts/python.exe pipeline/subtitle_to_audio.py`；`pipeline/smart_dub.py` 仅借鉴 C/A/B 策略，不用于生产。
- Render：由新 Runner 在 TTS 后调用，直接烧录英上中下字幕；编码与验收见 [DESIGN](DESIGN.md) §6。
- 测试：`python -m pytest -q`，由 verify 维护 `tests/`。
- 历史 30 秒 smoke 证据：`workspace/smoke30/output/smoke30_dubbed.mp4`；T-007 必须改用新 Runner 真实生成，禁止复用旧手工产物。

## 阶段导航

| 阶段 | 输入 → 输出 | 契约 |
|---|---|---|
| Stage0 | 视频/转写 → survey.json | Stage1 参数实测来源 |
| ASR/Aligner | WAV → transcript、词级 JSON | 子进程串行、VAD/模型卸载 |
| Stage1 | 对齐文本 + survey → 语义分段/缩短文本 | 唯一改写 owner，保术语/数字/限定条件 |
| Translate | 分段文本 → en/zh/bilingual SRT | Ollama `keep_alive=0` |
| TTS | 双语 SRT → clips/WAV/retimed SRT | C→A→B、真 B≤1.1、峰值 0.7 |
| Render | 原视频 + WAV + 双语 SRT → 烧录成片 | x264 CRF20/medium、AAC 48k/192k、三时长/抽帧 |
| Web | 上传/音色/SSE → 预览与下载 | [DESIGN](DESIGN.md) §7–§8 |

## 约束

- 8GB 显卡：VAD、ASR、Aligner、TTS 必须串行并显式释放；API 不载模型。
- 配置分工：`pipeline/asr/config.yaml` 是 ASR 链数值参数唯一来源；`pipeline/config.yaml` 是顶层阶段配置，其中 `stage4_render`（`:38-46`）本轮契约改为烧录，归 T-011，T-009 禁碰。
- 本机单用户、无数据库；**假设**上传不设人为大小上限（Lead 未给数值），本机应用仅检查磁盘并提示不足；默认音色 `voice_odette`。
- FFmpeg/FFprobe 只检查存在性；模型主路径为用户先重建环境，自动下载不作开发期功能。
- 公网部署由 Lead Phase 4 负责；用户自传音频克隆仅属后续扩展边界。
- 写边界：pipeline=`pipeline/`，backend=`server/`，frontend=`web/`，verify=`tests/`，architect=`docs/`。
