# 架构设计

> **冻结 2026-11-28，Lead 批准**。本文件同时是后端、Runner、前端及 design-review 的视觉契约。

## 1. 总体架构与进程模型

```text
React + TypeScript + Vite（web/）
  → HTTP / SSE
FastAPI + Uvicorn，单 worker（server/，API 不载模型）
  → 内存 FIFO + resource/jobs/{id}/job.json
单线程 Runner
  → server/asr/.venv 子进程：VAD / ASR / Aligner / Stage1 / Ollama 调用
  → server/tts/.venv 子进程：pipeline/subtitle_to_audio.py
  → Render / FFmpeg / FFprobe
```

- 同一时刻仅运行一个任务；ASR/TTS 子进程串行，退出即卸载对应模型。
- API 进程只负责校验、任务状态、事件和白名单文件服务，不导入或加载推理模型。
- Ollama 请求使用 `keep_alive=0`；8GB 显存约束下不允许模型并行常驻。
- SSE 提供任务进度，免长任务轮询；取消写 `cancel.flag` 并终止当前子进程的 Windows 进程树。
- TTS 唯一生产入口是 `pipeline/subtitle_to_audio.py`；`smart_dub.py` 仅作 C/A/B 策略借鉴，不照搬其截断等缺陷。

## 2. 目录布局与写边界

```text
pipeline/                  ASR、Stage0/1、TTS、Render 实现
server/                    FastAPI、Runner、安装启动脚本、双 venv
web/                       React + TS + Vite 单页前端
resource/jobs/{id}/
  input/                   原始上传
  work/                    阶段中间产物、cancel.flag
  output/                  最终视频、SRT、WAV
  job.json                 任务权威状态与文件清单
  events.jsonl             顺序事件审计
models/                    本地模型权重
server/asr/.venv/          ASR 独立环境
server/tts/.venv/          TTS 独立环境、CosyVoice 与音色
tests/                     verify 独占验收测试
docs/                      architect 独占契约与任务卡
```

写边界铁律：pipeline 只写 `pipeline/`，backend 只写 `server/`，frontend 只写 `web/`，verify 只写 `tests/`，architect 只写 `docs/`。实现 agent 不得写测试；验收测试由 verify 在 `tests/` 落地。

配置分工：`pipeline/asr/config.yaml` 是 ASR 链数值参数唯一来源；`pipeline/config.yaml` 是顶层阶段配置，其中 `stage4_render`（`:38-46`）本轮契约改为烧录。

产物永久保留至用户自删。文件服务只解析作业白名单内的四类最终产物，拒绝目录穿越及任意路径读取。

## 3. 数据契约

所有任务文件契约使用整数 `schema_version: 1`。`job.json` 至少包含：

| 字段 | 类型 | 契约 |
|---|---|---|
| `schema_version` | integer | 固定为 1，不兼容变更须递增并迁移 |
| `id` | string | 服务端生成的任务 ID，同时作为作业目录名 |
| `status` | string | `queued/running/cancelling/succeeded/failed/cancelled` |
| `stage` | string/null | `survey/asr/stage1/tts/render`；未进入阶段为 null |
| `percent` | number | 0–100；单调前进，终态成功为 100 |
| `error` | object/null | 失败时为 `{code,message}`，否则 null |
| `voice_id` | string | 默认 `voice_odette` |
| `artifacts` | array | `{kind,path}` 列表；kind 仅四类下载产物 |

`events.jsonl` 每行至少含 `seq`、`ts`、`payload`，其中 `payload` 与任务查询 API 同构。阶段文件先写同目录临时文件，再原子替换；重试按输入指纹和完整产物跳过已完成阶段，半成品不得视为成功。执行队列在内存中，任务与事件落盘；文件清单不引数据库。

## 4. 模型生命周期

- **VAD**：`pipeline/asr/inference.py:141-187` 当前加载后无卸载。契约要求该段使用结束后显式释放 VAD 对象并清理适用缓存，再进入后续模型阶段。
- **ASR/Aligner**：保持顺序加载与释放，不与 TTS 并行；阶段结束释放 Python 对象并调用适用的 `torch.cuda.empty_cache()`。
- **TTS 加载点**：`pipeline/smart_dub.py:145,158-166` 与 `pipeline/subtitle_to_audio.py:164-166,205-225`。两个入口的模型对象都必须在正常/异常路径退出前释放并清缓存；生产只调用后者，子进程退出作为最终资源边界。
- **Ollama**：仲裁和翻译请求均传 `keep_alive=0`，不得仅依赖默认 5 分钟保温；异常路径同样执行。
- API 与 Runner 主进程不得持有 CUDA 模型；推理只存在于对应 venv 子进程。

## 5. TTS 与 Stage1 协同

1. C：自然时长入槽，不修改音频。
2. A：仅使用合法间隙重定时，保证不重叠、不越界。
3. B：执行真实音频时间拉伸，范围仅 `1.0 < ratio ≤ 1.1`。
4. 仍超槽时 TTS 返回可审计的超槽结果，Runner 调 Stage1 缩短文本后重合成；Stage1 是唯一改写 owner，TTS 不改文本。
5. 最终仍不能入槽则任务失败。禁止音频截断、无上限 stretch、截断后保留旧 SRT。
6. 全片扫描峰值，异常句重合成，最终峰值归一 0.7；retimed SRT 必须与最终音频逐句一致。

## 6. Render 烧录契约

- 使用 subtitles 滤镜将双语字幕直接烧录到画面，英文在上、中文在下；推翻 `mov_text` 方案。
- 视频：x264，CRF20，preset medium；保持源分辨率和源帧率。
- 音频：AAC，48kHz，192kbps；配音不足部分以静音补足，禁止 `-shortest`。
- 输出前保留最终 WAV 与 retimed SRT；合成失败不得删除审计产物。
- 验收用 ffprobe 比较原视频、配音 WAV、输出成片时长，两两差不超过源视频 1 帧；对输出抽帧并确认可见双语字幕。

## 7. 字段级 API 规范

统一错误体为 `{code:string,message:string}`；语义错误使用 400、404、409、507。所有路径冻结如下。

### 7.1 创建任务

`POST /api/jobs`

- 请求：`multipart/form-data`；`video: File` 必填；`voice_id: string` 可选，默认 `voice_odette`。
- 先在保存文件前检查可用磁盘，不足返回 **507**，不创建可执行任务。
- 成功：**202**，`{id:string,status:"queued"}`。
- 缺少/非法视频或音色参数：**400**。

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

`stage` 为 null 或 `survey/asr/stage1/tts/render`；`percent` 为 0–100；失败时 `error` 为 `{code,message}`；`artifacts` 的 kind 仅 `video/bilingual_srt/zh_srt/wav`，仅列出已完整落盘产物。任务不存在返回 404。

### 7.3 取消任务

`POST /api/jobs/{id}/cancel` → **200** `{status:string}`，返回当前任务状态。创建 `cancel.flag`，并终止运行中的子进程树；完成后状态必须为 `cancelled`。任务不存在 404；已处终态且不可取消返回 409。

### 7.4 音色

`GET /api/voices` → **200**：

```json
{
  "default_voice_id": "voice_odette",
  "voices": [{"id":"voice_odette","name":"Odette","default":true}]
}
```

每项字段固定为 `id:string,name:string,default:boolean`。

### 7.5 任务事件

`GET /api/jobs/{id}/events`

- 响应 `text/event-stream`，无需长任务轮询。
- 每个事件携带递增 `id: {seq}`，`data:` 为与 `GET /api/jobs/{id}` 完全相同的 JSON payload。
- 事件来源为 `events.jsonl`，成功、失败、取消终态均发送最终 payload。

### 7.6 产物文件

`GET /api/jobs/{id}/artifacts/{kind}?disposition=inline|attachment`

- `kind` 仅 `video|bilingual_srt|zh_srt|wav`；`disposition` 缺省 `inline`。
- 支持 HTTP `Range`，有效分段返回 206；attachment 设置下载响应头。
- 任务/产物不存在 404，非法 kind/disposition 400，产物未就绪或状态冲突 409。

## 8. 前端设计与视觉契约

### 8.1 组件与交互流

- `UploadPanel`：选择/拖入本地视频，展示文件信息与磁盘/校验错误。
- `VoiceSelect`：加载音色，默认 Odette。
- `JobProgress`：建立 SSE，显示阶段、百分比、失败错误；提供取消及取消中状态。
- `SubtitlePreview`：预览双语 SRT，展示英上中下顺序。
- `VideoPreview`：预览烧录成片与本地 demo 样片。
- `ArtifactDownloads`：成片、双语 SRT、中文 SRT、WAV 下载。
- `ErrorState` / `CancelButton`：覆盖上传失败、运行失败、取消、终态和 SSE 异常提示。

主流程为“上传 → 音色 → SSE 进度 → 双语 SRT/烧录片预览 → 下载”。失败保留可重试入口与错误详情；取消需确认并反映真实终态，不能用前端假象代替取消结果。

### 8.2 api/demo 隔离

生产客户端位于 `web/src/api/`，demo 数据与只读 client 位于 `web/src/demo/`，两者命名空间独立。demo 只使用内置只读 job 和本地样片，不上传、不启动真实任务、不写生产事件，也不得复用会触发副作用的生产 client。

### 8.3 视觉要点

单页、清晰的一步接一步工作区；上传与音色为主操作区，进度为强视觉状态区，字幕和视频预览并列或顺序呈现，下载集中在产物区。失败、取消中、已取消和成功必须有可区分且文字可读的样式；长文件名、长错误和窄屏不得破坏布局。design-review 以本节与上述组件/状态完整性为准。

## 9. 失败处理

- 磁盘不足在接收前返回 507；非法输入 400，不存在资源 404，状态冲突 409。
- 阶段采用原子落盘与幂等重试；失败保留完整产物和错误，不将半成品登记为可下载。
- Ollama/模型缺失在对应前置检查明确失败；FFmpeg/FFprobe 只做存在性检查。
- 超槽经 Stage1 缩短和重合成后仍失败，任务失败；不得用截断或无上限拉伸伪装成功。
- 取消写标志并终止 Windows 进程树，最终状态落盘；永久产物仅用户自删。

## 10. 测试策略

- verify 独占 `tests/`；ASR 文本单测之外，必须补 Stage0/1、TTS、VAD/模型生命周期、Runner、API、Render 和前端契约测试。
- TTS 测试验证真实 B 拉伸上限、禁止截断/旧 SRT、retimed 一致性、峰值 0.7 和卸载/清缓存。
- Windows 取消验收必须真实终止含子进程/孙进程的进程树，不以 mock 代替。
- 最终使用新 Runner 对真实样片 smoke，禁止复用旧手工产物；执行 ffprobe 三时长和抽帧字幕检查。
- 测试可用假模型/monkeypatch 做单元覆盖，但 T-007 的真实 smoke 不得用其替代真实链路。
