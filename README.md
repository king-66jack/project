<p align="center">
  <img src="docs/assets/readme/banner.png" alt="DubStudio：英文视频，中文成片" width="100%">
</p>

<h1 align="center">DubStudio</h1>

<p align="center">
  把英文视频说成中文：本机离线完成语音识别、术语保真翻译、中文配音、时间压缩与双语字幕烧录。
</p>

<p align="center">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%2F11_x64-0078D6?style=flat-square&logo=windows">
  <img alt="Electron" src="https://img.shields.io/badge/Electron-45-47848F?style=flat-square&logo=electron">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python">
  <img alt="Local first" src="https://img.shields.io/badge/local--first-offline-2f6f5e?style=flat-square">
  <img alt="Tests" src="https://img.shields.io/badge/tests-pytest%20%2B%20vitest-0A9EDC?style=flat-square">
</p>

<p align="center">
  <a href="#效果示例">效果示例</a> ·
  <a href="#能做什么">功能</a> ·
  <a href="#工作流">工作流</a> ·
  <a href="#构建与安装">安装</a> ·
  <a href="#常见问题">常见问题</a> ·
  <a href="docs/TASKS.md">任务卡</a>
</p>

> **本机优先。** 单机、单用户、只监听 `127.0.0.1`；不引入数据库，视频、字幕、音轨与任务记录都留在本机，直到你手动删除。

---

## 效果示例

一次任务同时产出四类文件：**成片 MP4（英上中下双语硬字幕）**、**双语 SRT**、**中文字幕 SRT**、**中文配音 WAV**。

<p align="center">
  <img src="docs/assets/readme/03-detail-1440.png" alt="任务详情：成片预览、双语字幕对话区与产物下载" width="100%">
</p>

仓库自带一段 15 秒内置样片，可以直接体验完整界面与产物：

| 产物 | 文件 |
| --- | --- |
| 成片预览 | [sample.mp4](web/demo/public/sample.mp4)（1280×720 · 25fps · 双语字幕已烧录） |
| 双语字幕 | [bilingual.srt](web/demo/public/bilingual.srt) |
| 中文字幕 | [zh.srt](web/demo/public/zh.srt) |
| 中文音轨 | [sample.wav](web/demo/public/sample.wav) |

> 截图与样片来自仓库内的静态演示（真实前端组件 + 只读样例数据），不连接后端、不上传文件。

## 能做什么

| 能力 | 说明 |
| --- | --- |
| **双语成片** | 英上中下双语字幕直接烧录，H.264 + AAC，输出可播放 MP4 |
| **中文配音** | CosyVoice3 零样本音色，按完整语义单元自然合成，峰值过高自动重试 |
| **双语字幕** | 单元级翻译，保留术语、数字与限定条件，输出英中对照 SRT |
| **独立音轨** | 单独导出中文 WAV，便于二次剪辑 |
| **时间压缩** | 以音频为主轴压缩视频：静音段冻结帧、运动段限速，成片不再拖沓 |
| **任务库** | 历史任务、状态筛选、失败原因、刷新恢复、终态删除 |
| **音色管理** | 内置音色 + 上传参考音频创建零样本音色 |
| **本地闭环** | 模型、任务、产物全部留在本机；不依赖云服务，不上传视频 |

输入限制：`.mp4`，单个文件 ≤ **1 GiB**；串行单任务，适合 8GB 显存的本机环境。

## 工作流

<p align="center">
  <img src="docs/assets/readme/pipeline.png" alt="DubStudio 六段流水线" width="100%">
</p>

| 阶段 | 做什么 | 关键技术 |
| --- | --- | --- |
| 语音识别 | 转写、词级时间戳、VAD 切块 | Qwen3-ASR-1.7B + Qwen3-ForcedAligner-0.6B |
| 语义切分 | 按完整语义单元切分/缩短，保留术语与数字 | 本地规则 + Ollama LLM 仲裁 |
| 中文翻译 | 单元级翻译，数字多重集与术语锚校验 | Ollama `qwen3:4b-instruct-2507-q4_K_M` |
| 中文配音 | 自然时长合成、峰值修复、单元停顿 | Fun-CosyVoice3-0.5B（零样本） |
| 时间压缩 | 音频为主轴，静音冻结、运动限速、连续映射 | ffmpeg + OpenCV（纯 CPU） |
| 字幕烧录 | retimed 双语字幕烧录与 mux | FFmpeg x264 CRF20 / AAC 48kHz |

工程约束：8GB 显存下 VAD、ASR、对齐、TTS **顺序加载、用完即卸载**；API 进程不加载模型；时间压缩阶段不占 GPU。

## 界面预览

| 工作台 | 任务库 |
| --- | --- |
| ![工作台](docs/assets/readme/01-workbench-1440.png) | ![任务库](docs/assets/readme/02-library-1440.png) |

任务详情：左侧成片预览，右侧双语字幕对话区，支持全文搜索、命中高亮、点击定位、滚动跟随与产物下载。

<p align="center">
  <img src="docs/assets/readme/04-workbench-390.png" alt="移动端工作台" width="360">
</p>

## 构建与安装

### 环境要求

| 项目 | 要求 |
| --- | --- |
| 系统 | Windows 10 / 11 x64 |
| 显卡 | NVIDIA，约 8GB 显存（模型串行加载） |
| 磁盘 | 安装目录预留约 **26GB**（Python 运行时 + 模型），另需任务输入/输出空间 |
| 外部服务 | [Ollama](https://ollama.com/) 常驻，并已拉取 `qwen3:4b-instruct-2507-q4_K_M` |
| 构建环境 | Node.js 20+；首次构建需要联网下载内置 Python 与依赖 |

```bash
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

### 构建安装包

```bash
git clone https://github.com/king-66jack/project.git
cd project

npm --prefix web install

# 构建机需要 ffmpeg / ffprobe；默认路径可用 STUDYHACK_FFMPEG_DIR 覆盖
export STUDYHACK_FFMPEG_DIR="D:/ffmpeg-8.0.1-essentials_build/bin"   # PowerShell: $env:STUDYHACK_FFMPEG_DIR="..."

npm --prefix web run desktop:build
```

产物：`web/desktop/release/DubStudio-0.1.0-x64-setup.exe`（约 210MB，安装包本身不含 26GB 模型）。

### 安装与首次启动

1. 运行安装包，选择安装目录（`runtime\` 与 `models\` 会并列创建在安装目录下）。
2. 首次启动进入设置向导：先只读展示安装位置与旧数据提示，再检查环境。
3. 确认后安装运行环境与模型（约 26GB，需要联网）。安装进度、失败原因与重试都可见。
4. 进入工作台，上传视频、选择音色、开始生成；完成后在任务详情预览并下载四类产物。

说明：

- 安装目录中只有 `runtime\` 与 `models\` 对当前用户可写，其余载荷只读。
- 升级/卸载默认**保留** `runtime\` 与 `models\`（约 26GB），重装可复用；不需要时手动删除。
- 用户数据目录可选，用于存放 `jobs\` 与 `voices\`。

### 从源码开发

```bash
# 后端：检查/重建 ASR、TTS 双 venv，检查模型与 Ollama，然后启动 FastAPI（需先安装 uv）
server\setup_and_start.bat

# 前端：Vite 开发服务器，/api 代理到 127.0.0.1:8000
npm --prefix web install
npm --prefix web run dev
```

构建静态演示站（真实组件 + 内置只读样例，零后端）：

```bash
npm --prefix web run build
# 然后用任意静态服务器托管 web/dist，访问 http://127.0.0.1:4173/demo/
```

## 目录结构

```text
pipeline/             # ASR、语义切分、翻译、TTS、时间压缩与渲染编排
  asr/                # 语音识别 / 对齐 / LLM 仲裁 / 翻译
server/               # FastAPI、单线程 Runner、安装引导与检查
  asr/  tts/          # 两个隔离的 Python 3.12 环境与模型依赖
  runtime_bootstrap.py# 首装：venv、pip、模型下载与进度
web/                  # React + TypeScript + Vite 单页前端
  desktop/            # Electron 壳、NSIS 安装器与打包配置
  demo/               # 独立静态演示站（内置样片）
models/               # 本地模型（约 15GB，不入仓）
resource/jobs/        # 任务输入/输出、job.json、events.jsonl
docs/                 # SPEC / DESIGN / TASKS / 任务卡
tests/                # pipeline、server、web、e2e 测试与验收脚本
```

## 测试

```bash
# Python：服务端、流水线与安装引导
server\asr\.venv\Scripts\python.exe -m pytest -q

# 前端：Vitest
npm --prefix web test

# 安装态验收：目录布局 / ACL / 卸载保留 / 端到端编排
powershell -NoProfile -File tests\web\verify_t043_end_to_end.ps1
```

任务卡与验收记录见 [docs/TASKS.md](docs/TASKS.md)；契约见 [SPEC](docs/SPEC.md)、[DESIGN](docs/DESIGN.md) 与 [项目地图](docs/MAP.md)。

## 常见问题

**首次安装下载很慢或超时？**  
首次安装需要下载 Python 运行时、pip 依赖与模型，网络受限环境请先准备代理；PyTorch 使用官方 cu124 源下载。

**能否把别人的 `.venv` 直接搬过来？**  
不能。Windows 虚拟环境不可重定位（`pyvenv.cfg` 与脚本内路径写死），请让安装向导重建。

**翻译阶段失败？**  
先确认 Ollama 正在运行，且 `qwen3:4b-instruct-2507-q4_K_M` 已拉取；失败原因会显示在任务详情。

**卸载后磁盘没有释放？**  
`runtime\` 与 `models\` 是跨版本复用的运行资产，默认保留；不需要时到安装目录手动删除。

**视频为什么变短了？**  
时间压缩以中文音频为主轴：静音段用冻结帧承载、运动段限速，成片短于源视频属于预期。

## 工程协作

本项目由固定角色的智能体流水线交付：`architect` 冻结契约与任务卡，`backend` / `frontend` / `pipeline` 分别实现服务端、界面与流水线，`explorer` / `debugger` 定位问题，`verify` 只写测试并给出 PASS/FAIL 证据，`reviewer` 做只读审查。每一张任务卡都包含输入证据、冻结契约、验收命令与验收记录，可在 [docs/tasks](docs/tasks/) 逐项追溯。

## 文档

- [项目地图](docs/MAP.md) — 目录职责、入口命令、阶段导航
- [产品规格](docs/SPEC.md) — 功能与质量契约
- [设计](docs/DESIGN.md) — 架构、时间轴、渲染与界面契约
- [任务列表](docs/TASKS.md) — T-001 ～ T-044 状态与验收记录
- [任务卡](docs/tasks/) — 每项改动的边界、证据与验收

## 致谢

[Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) · [CosyVoice](https://github.com/FunAudioLLM/CosyVoice) · [Ollama](https://ollama.com/) · [FFmpeg](https://ffmpeg.org/) · [python-build-standalone](https://github.com/astral-sh/python-build-standalone) · [Electron](https://www.electronjs.org/) · [electron-builder](https://www.electron.build/)

## 许可

仓库暂未附带 LICENSE 文件，默认保留所有权利；如需转载、复用或商用，请先联系作者。
