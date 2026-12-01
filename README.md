<p align="center">
  <img src="assets/readme/banner.png" alt="DubStudio：英文视频，中文成片" width="100%">
</p>

<h1 align="center">DubStudio</h1>

<p align="center">
  把英文视频变成中文成片：中文配音、双语字幕、一键烧录，全程在本机完成。
</p>

<p align="center">
  <a href="https://github.com/king-66jack/project/releases/latest">
    <img alt="下载 Windows 安装包" src="https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD-Windows%20x64-e8b54a?style=for-the-badge&logo=windows&logoColor=0e1a1f">
  </a>
</p>

<p align="center">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%2F11_x64-0078D6?style=flat-square&logo=windows">
  <img alt="本地离线" src="https://img.shields.io/badge/%E6%9C%AC%E5%9C%B0%E7%A6%BB%E7%BA%BF-%E6%95%B0%E6%8D%AE%E4%B8%8D%E5%87%BA%E6%9C%AC%E6%9C%BA-2f6f5e?style=flat-square">
  <img alt="中文配音" src="https://img.shields.io/badge/%E4%B8%AD%E6%96%87%E9%85%8D%E9%9F%B3-%E8%87%AA%E7%84%B6%E9%9F%B3%E8%89%B2-e8b54a?style=flat-square">
  <img alt="双语字幕" src="https://img.shields.io/badge/%E5%8F%8C%E8%AF%AD%E5%AD%97%E5%B9%95-%E8%8B%B1%E4%B8%8A%E4%B8%AD%E4%B8%8B-0A9EDC?style=flat-square">
</p>

<p align="center">
  <a href="#效果示例">效果示例</a> ·
  <a href="#能做什么">功能</a> ·
  <a href="#界面预览">界面</a> ·
  <a href="https://github.com/king-66jack/project/releases/latest">下载</a> ·
  <a href="#安装与使用">安装</a> ·
  <a href="#常见问题">常见问题</a>
</p>

> **不需要上传视频，不需要云服务。** 视频、字幕、音轨和任务记录都留在本机，直到你手动删除。

---

## 效果示例

一次任务同时产出四类文件：**成片 MP4（英上中下双语硬字幕）**、**双语 SRT**、**中文字幕 SRT**、**中文配音 WAV**。

<p align="center">
  <img src="assets/readme/03-detail-1440.png" alt="任务详情：成片预览、双语字幕与产物下载" width="100%">
</p>

仓库自带一段 15 秒样片，可以直接查看成片、字幕与音轨：

| 内容 | 文件 |
| --- | --- |
| 成片样片 | [sample.mp4](web/demo/public/sample.mp4)（1280×720 · 25fps · 双语字幕已烧录） |
| 双语字幕 | [bilingual.srt](web/demo/public/bilingual.srt) |
| 中文字幕 | [zh.srt](web/demo/public/zh.srt) |
| 中文音轨 | [sample.wav](web/demo/public/sample.wav) |

> 截图与样片来自内置演示界面，不连接后端、不上传文件。

## 能做什么

| 能力 | 说明 |
| --- | --- |
| **双语成片** | 英上中下双语字幕直接烧录，输出可播放 MP4 |
| **中文配音** | 自然中文配音，支持内置音色与上传自己的音色 |
| **双语字幕** | 逐句英中对照，保留术语、数字与限定条件 |
| **独立音轨** | 单独导出中文 WAV，方便二次剪辑 |
| **时间压缩** | 静音处加速、保留画面节奏，成片更紧凑 |
| **任务库** | 历史任务、状态筛选、失败原因、刷新恢复、终态删除 |
| **音色管理** | 内置音色，也可上传参考音频创建专属音色 |
| **本地闭环** | 模型、任务与产物全部留在本机，不依赖云服务 |

输入限制：`.mp4`，单个文件 ≤ **1 GiB**；一次处理一个任务，适合家用电脑。

## 界面预览

| 工作台 | 任务库 |
| --- | --- |
| ![工作台](assets/readme/01-workbench-1440.png) | ![任务库](assets/readme/02-library-1440.png) |

任务详情：左侧成片预览，右侧双语字幕，可搜索、点句定位、跟随播放，并下载四类产物。

<p align="center">
  <img src="assets/readme/04-workbench-390.png" alt="移动端工作台" width="360">
</p>

## 安装与使用

### 电脑要求

| 项目 | 要求 |
| --- | --- |
| 系统 | Windows 10 / 11 x64 |
| 显卡 | NVIDIA，约 8GB 显存 |
| 磁盘 | 首次配置预留约 **26GB**，另需任务输入/输出空间 |
| 外部服务 | 安装并保持 [Ollama](https://ollama.com/) 运行 |

首次配置需要联网下载运行环境与模型，约 26GB；安装完成后可离线使用。

两种使用方式：普通用户直接下载安装包；开发者可以从源码运行，或自行构建安装包。

### 安装（Windows 安装包）

1. 打开 [Releases](https://github.com/king-66jack/project/releases/latest)，下载 `DubStudio-0.1.0-x64-setup.exe`（约 210MB），运行并选择安装目录。
2. 首次启动进入设置向导，先确认安装位置，再检查电脑环境。
3. 确认后等待运行环境与模型安装完成；进度和失败原因都会显示。
4. 进入工作台，上传视频、选择音色，然后开始生成。

> 安装包 SHA256：`434983F482E80F5CA74F155326F22C703B105A4A9569F73A75244DE83BFC008F`

### 使用

1. 选择本地 MP4（≤1 GiB），可同时选择喜欢的音色。
2. 点击开始生成，在任务详情查看六段进度。
3. 完成后预览成片，下载 MP4、双语 SRT、中文 SRT 与中文 WAV。
4. 任务会一直保留，直到你在任务库中删除。

### 数据与卸载

- 所有视频、字幕、音轨和任务记录都保存在本机。
- 卸载时会保留约 26GB 的运行环境与模型，重装后可直接复用；不需要时到安装目录手动删除。

### 从源码运行（开发者）

需要 Node.js 20+、Python 3.12、[uv](https://docs.astral.sh/uv/)、FFmpeg 和 Ollama。

```bat
npm --prefix web install
server\setup_and_start.bat
```

脚本会检查或重建语音识别与配音环境、检查模型和 Ollama，然后启动后端与前端。

### 构建安装包（开发者）

构建机需要 Node.js 20+ 与 FFmpeg，并设置 FFmpeg 的 `bin` 目录：

```bat
set STUDYHACK_FFMPEG_DIR=D:\ffmpeg-8.0.1-essentials_build\bin
npm --prefix web run desktop:build
```

产物为 `web/desktop/release/DubStudio-0.1.0-x64-setup.exe`。首次构建会联网下载内置 Python 与依赖；安装后的首次配置仍需下载约 26GB 模型。

## 常见问题

**首次配置下载很慢或失败？**  
首次配置需要下载约 26GB 的运行环境与模型，网络受限时请先准备代理，然后重试。

**翻译阶段失败？**  
确认 Ollama 正在运行，并按安装向导提示拉取所需模型。

**磁盘空间不够？**  
首次配置约需 26GB，另需留出视频与成片的存放空间。

**卸载后磁盘没有释放？**  
运行环境与模型默认保留以便重装复用；不需要时可手动删除安装目录中的运行环境与模型文件夹。

**成片为什么比原视频短？**  
视频会配合中文配音压缩节奏：静音处更快、保留画面变化，成片更紧凑属于正常现象。

**支持哪些文件？**  
目前支持 `.mp4`，单个文件不超过 1 GiB。

## 许可

仓库暂未附带 LICENSE 文件，默认保留所有权利；如需转载、复用或商用，请先联系作者。
