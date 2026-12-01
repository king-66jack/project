# T-025 字幕密度与显示时长硬门

> 修订冻结 2026-11-28，Lead 批准。Phase 2 已闭合，本卡为 POST-P2 独立任务；初版状态 TODO，本轮 Lead 最终确认改 DONE，收口证据见文末。

- **ID**：T-025
- **标题**：Compress 字幕密度与显示时长硬门
- **负责 agent**：pipeline
- **改动边界**：只改 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`；运行时可按契约写 Compress 作业目录内的审计 JSON。不改 `server/`、`web/`、`tests/`、环境、lock、其他配置段或历史任务卡。
- **依赖**：T-012；Phase 2 收口后独立串行。pipeline 完成实现后，verify 才在 `tests/` 写/跑正式验收。
- **输入**：`docs/SPEC.md` §6；`docs/DESIGN.md` §5.10；`pipeline/stage3_compress.py:1298-1778,1962-2121`；`pipeline/config.yaml:78-96`。
- **状态**：DONE（Lead 最终确认）

## 目标

把 T-012 的显示级可读性软目标升级为 Compress 成功前置硬门：最终中文 SRT 与双语 SRT 的每条 cue 都必须同时满足密度、行数和最短显示时间；无法在冻结时间轴内满足时明确失败，不以删字、缩字、改音频或扩时间轴伪装成功。

## 冻结规则

### 字符与行数口径

- 英文每行≤**42** 字符，中文每行≤**20** 字符；英文、中文各≤**2** 行。双语 cue 为英上中下，两种语言各自独立计数。
- 字符按 Unicode code point（Python `len`）计数，不是字节、显示宽度、字形簇或 UTF-16 单元；空格、标点、数字计入，显式换行不计。组合字符逐 code point 计，例如 `e` + U+0301 = 2。
- CRLF/CR 先统一为 LF；不得用 trim、空白折叠、全半角转换、Unicode 归一化或删标点绕过计数。文本块内不得有空行；cue 必须同时有非空英文与中文。
- 含边界合格：英文 42、中文 20、2 行、800ms 通过；英文 43、中文 21、3 行、799ms 失败。

### 时间与 span

- 每条 `end-start`≥**0.800s**，按最终 SRT 的整数毫秒时间戳计算；800ms 通过，799ms 失败，不用帧数或浮点 epsilon 放宽。
- 每条 sub-cue 必须位于其冻结 unit span 内；首条起点/末条终点与 unit span 一致，同 unit sub-cue 首尾相接、不重叠；跨 unit 不重叠且保持既有顺序和间隙。
- 不得借用相邻 unit 或 unit 外停顿。若 unit span<800ms，或所需 sub-cue 数 `n > floor(unit_span_ms / 800)`，现有时间轴不可满足，必须失败。

### 文本、配对与不可变量

- 只允许在冻结 unit span 内重排换行、拆成英中成对 sub-cue、调整显示时间。
- 每个 unit/语言的非空白 Unicode code point 序列必须与原输入完全一致；英文词序列、中文连续 ASCII 词序列不得变化。空白仅可随换行/切分移动，不得在词内增删或用于绕过计数。
- 切点优先落在英中对应的句读/语义边界，不得为凑条数跨句重排或把不同句义硬配；同一 unit 的英中 sub-cue 数一致、逐条同序同时间。双语 SRT 与中文 SRT 的 cue 数、顺序、unit 归属和起止时间一致。
- 禁止叠字、截字、缩字、改述、省略、拆英文词/中文 ASCII 词，或用 `.../…` 代替删除内容；禁止把超限内容静默保留在最终 SRT 或烧录层。
- 配音音频采样/内容、`compress_map` 的映射与 unit span、最终 WAV/无声片/成片总时长均不得改变；`compress_map.json` 仅可追加硬门审计，既有 `map.segments/map.units/durations` 时间值必须保持。

## 实现契约

- 在 `stage3_compress.subtitle_gate` 增加并校验：`en_line_chars: 42`、`zh_line_chars: 20`、`max_lines: 2`、`min_duration_seconds: 0.8`。缺键、类型错误或值放宽均受控失败，不回退软门槛。
- 在单元 span 冻结后、写最终 SRT 前执行硬门；根据文本容量与时间容量求可行 sub-cue 数，显式折行并做整数毫秒分配。
- 成功时原子更新 `compress_map.json` 的 `checks.subtitles`：保留既有字段，新增 `hard_gate`，至少含 `status/counting/rules/violations/paired/order_preserved/text_preserved/unit_spans_preserved/audio_unchanged/map_unchanged/total_duration_unchanged`；`violations=[]`、`over_limit_cues=[]`。逐 cue 记录 `unit_id/sub_cue_index/start/end/duration_ms/en_lines/zh_lines/en_line_lengths/zh_line_lengths`。
- 失败时抛错前原子写 `resource/jobs/{id}/work/compress/subtitle_gate_failure.json`：`schema_version:1/status:"failed"/stage:"compress"/error/inputs/rules/frozen_units/candidate_cues/violations/invariants`。`error.code="subtitle_gate_failed"`；`inputs` 含 manifest/VAD/音频/视频路径与 SHA-256；`frozen_units` 含 unit span 与原始英中文本；`candidate_cues` 保留失败候选；`violations` 逐项含 unit、cue、语言、实测值/上限/原因。该文件只作审计，不登记为可下载产物。
- stderr 首行固定 `SUBTITLE_GATE_FAILED`，中间写 JSON violations，末行重复 `SUBTITLE_GATE_FAILED audit=<绝对路径>`，确保 Runner stderr 尾部截断仍保留标记与路径；CLI 返回非 0。沿用 Runner 现有语义落 `status=failed/stage=compress/error.code=compress_failed`，message 必须保留标记与审计路径；不发布中/双语 SRT、WAV 或成片。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_subtitle_density_gate.py -k "limits or unicode"`。
   - 断言：42/43、20/21、2/3 行、800/799ms 边界；空格/标点/数字计入；组合字符按 code point；CRLF 归一；不得 trim/折叠/归一化绕过；英文词与中文 ASCII 词不可拆。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_subtitle_density_gate.py -k "pairing or invariants"`。
   - 断言：英中逐条配对、双语/中文 SRT 同步；非空白字符序列与词序列不重/不丢/不改；首尾 span 与内部连续/不重叠；音频 PCM、`compress_map.segments/units/durations`、总时长与加硬门前基线一致。
3. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_subtitle_density_gate.py -k "failure or cli"`。
   - 断言：构造 span<0.8s、时间容量不足、不可拆词超限等样例，均抛 `CompressError`；stderr 首行/末行/CLI 非 0/`subtitle_gate_failure.json` 完整；无超限最终 SRT 被写出或登记，失败不降级为 warning。
4. 命令：`server/.venv/Scripts/python.exe -m unittest tests.server.test_runner_subtitle_gate_failure`。
   - 断言：Runner 终态为 `failed`、`stage=compress`、`error.code=compress_failed`，message 含 `SUBTITLE_GATE_FAILED` 与审计路径；`job.json`/SSE 一致，产物列表无字幕/WAV/成片。
5. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_compression_media.py tests/pipeline/test_compression_regressions.py`。
   - 断言：T-012 压缩映射、运动限速、CPU-only、最终时长与 SRT 时间轴回归不失败；成功审计 `violations=[]`、`over_limit_cues=[]`。

**正式测试由 verify 写入 `tests/`，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- 禁止改音频、`compress_map` 时间映射、unit span、总时长或 Render 时间轴职责。
- 禁止叠字、截字、缩字、改述、拆词、静默保留超限内容，或失败后继续发布/烧录。
- 禁止把硬门降级为 warning、软目标或“尽可能满足”；不得借用 unit 外时间。
- 禁止改环境、lock、依赖、`server/`、`web/`、`tests/` 或其他配置段。
- 本轮收口更新仅限 `docs/`；禁止借状态同步改业务代码、环境、lock 或提交 git，DONE 以 Lead 最终确认及下述验收证据为准。

## 收口记录（Lead 最终确认）

- **实现边界**：仅 `pipeline/stage3_compress.py` 与 `pipeline/config.yaml` 的 `stage3_compress.subtitle_gate`。
- **测试边界**：verify 正式验收仅落 `tests/`；本次状态同步只改 `docs/`，未改业务代码、环境或 lock，未提交 git。
- **验收结论**：字幕密度、Unicode 计数、英中配对、文本/顺序、冻结 unit span、音频/压缩图/总时长不变量及失败审计/CLI/Runner 语义均通过；真实样片 Compress→Render 链路通过。

| 验收项 | 最终证据 |
|---|---|
| limits / unicode | **49 passed** |
| pairing / invariants | **5 passed** |
| failure / CLI | **10 passed** |
| Runner 失败接线 | **1 test OK** |
| 压缩映射与媒体回归 | **9 passed** |
| `tests/web/` | **13 passed** |
| server Runner/API unittest | **21 OK** |
| 全量 pytest | **695 passed / 30 skipped** |
| 30 秒真实样片 Compress→Render | **PASS** |

上述专项命令见“验收项”第 1–5 项；全量命令为 `server/asr/.venv/Scripts/python.exe -m pytest -q`，前端回归为同解释器下的 `tests/web/`，server Runner/API 为现有 `server/.venv/Scripts/python.exe -m unittest` 指定套件。
