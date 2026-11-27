# ARCHITECTURE.md — 架构契约

> 本文件是项目红线。Codex 每次会话必读全文。
> 违反 R1–R12 任一条即验收失败，无论功能是否跑通。

## 0. 本文件的使用规则

- 本文件是**架构契约**，优先级高于任何临时指令；与实现提示词冲突时以本文件为准。
- 分工：本文件 = 不变契约（做什么、不许做什么）；`IMPLEMENTATION_PLAN.md` = 执行序列（现在做哪一步）。
- 数值参数运行时**只从 `config.yaml` 读取**（R9）。本文件表格为默认基线，`config.yaml` 必须与之一致，一致性由测试保证。
- 修改本文件必须在第 13 节登记变更。

## 1. 项目目标与产物

| 项       | 定义                                                         |
| -------- | ------------------------------------------------------------ |
| 输入     | `resource/video/*.mp4`，英语名校公开课，单条时长 > 1 小时    |
| 最终产物 | `resource/subtitle/<video>.srt`，**单文件双语，英文在上、中文在下** |
| 中间产物 | `resource/subtitle/<video>.en.srt`，纯英文，供 A/B 与调试    |
| 硬指标   | 单 cue 总行数 ≤ 3；英文 ≤ 2 行；中文 1 行（硬上限 2）        |

**非目标（禁止自行实现）**：全文改写/润色、多语种、说话人分离、语音合成、字幕烧制。

## 2. 分层数据契约

### 2.1 事实层（只读，不可变）

`resource/alignment/<video>/full.json` —— 沿用现有结构，**不得增删改任何字段**。

| 字段                                    | 说明                                                         |
| --------------------------------------- | ------------------------------------------------------------ |
| `video_name` / `language` / `languages` | 现有                                                         |
| `words[]`                               | `text`, `start_time`, `end_time`, `global_start_time`, `global_end_time` |

`resource/alignment/<video>/chunk_XXXX.json` 同时含 `transcription` 与 `words`，是 3.1 阶段映射的输入。

### 2.2 标注层（只加不改）

- 逐块：`refine/<video>/chunks/chunk_XXXX.json`
- 全局：`refine/<video>/annotations.json`，**与 `full.json.words` 等长同序**

```json
{ "idx": 1, "text": "today", "asr_span": [3, 8],
  "punct_after": ",", "match": "exact", "sentence_id": 17 }
```

| 字段          | 规则                                                         |
| ------------- | ------------------------------------------------------------ |
| `idx`         | 全局词索引                                                   |
| `text`        | 对齐器原文副本，**仅用于合并断言**                           |
| `asr_span`    | 该词在**所属 chunk 的 transcription** 中的字符区间 `[s, e)`；无法映射时 `null` |
| `punct_after` | 区间后间隙中的标点；无则 `""`；fallback 时必须 `""`          |
| `match`       | `exact` \| `fuzzy` \| `fallback`                             |
| `sentence_id` | NLP-B 写入，LLM 仲裁可覆写                                   |

**合并断言**：长度相等 + 逐项 `text` 相等，任一不符**立即报错终止**（R12 的唯一例外）。

逐块文件另含 `stats: {exact, fuzzy, fallback}`；fallback 占比 > 1% 打警告。

### 2.3 补丁层（纠错指令）

`refine/<video>/edits.json`；被拒补丁写 `refine/<video>/rejected.json`（附 `reject_reason`）。

```json
[ { "op": "delete",  "span": [42, 42], "source": "nlp", "reason": "filler:um" },
  { "op": "replace", "span": [44, 45], "text": "Kahneman's",
    "source": "glossary", "reason": "term:Kahneman" } ]
```

| 字段     | 规则                                              |
| -------- | ------------------------------------------------- |
| `op`     | 仅 `replace` \| `delete`。**v1 禁止 insert**      |
| `span`   | `[i, j]` **闭区间源词索引**，支持 1:1 / N:1 / 1:N |
| `text`   | `replace` 必填；显示字符串，不再切词              |
| `source` | `glossary` \| `nlp` \| `llm`                      |
| `reason` | 必填，可审计                                      |

**时间戳继承**：span 显示时间 = 首词 `global_start_time` ~ 末词 `global_end_time`。span 在显示层为**原子单元**，不可拆分。

### 2.4 显示层

`refine/<video>/cues.json`

```json
{ "cue_id": 128, "sentence_id": 17, "word_span": [1520, 1533],
  "start": 812.34, "end": 816.90,
  "en_lines": ["So the router looks up the destination", "in its forwarding table."],
  "zh_lines": ["路由器会查一下目的地址", "在它自己的转发表里"] }
```

### 2.5 其余产物路径

| 路径                                     | 内容                                                         |
| ---------------------------------------- | ------------------------------------------------------------ |
| `refine/<video>/flags.json`              | NLP 产出的疑难标记                                           |
| `refine/<video>/mapping/metrics.json`    | mapping 阶段指标（含 `elapsed_seconds`）                     |
| `refine/<video>/nlp_a/metrics.json`      | NLP-A 阶段指标（含 `elapsed_seconds`）                       |
| `refine/<video>/nlp_b/metrics.json`      | NLP-B 阶段指标（含 `elapsed_seconds`）                       |
| `refine/<video>/metrics.json`            | split 阶段指标（含 `elapsed_seconds` / `run_id`）            |
| `refine/<video>/llm/tasks/*.json`        | 仲裁审计：输入/原始输出/裁决/门结果                          |
| `refine/<video>/unresolved.json`         | 仲裁与压缩阶梯的残余清单                                     |
| `refine/<video>/translation.json`        | `cue_id → zh` 缓存，断点续跑                                 |
| `refine/<video>/translate/blocks/*.json` | 翻译块审计                                                   |
| `glossary/<course>/`                     | `materials/`, `term_pool.json`, `candidates.tsv`, `glossary.json` |

## 3. 目录布局

**代码与文档在 `SCRIPT_DIR`（`asr/`），数据在 `PROJECT_ROOT`。**

```
asr/                          代码与文档
  inference.py                现有，仅新增阶段调用
  ARCHITECTURE.md  IMPLEMENTATION_PLAN.md  config.yaml
  templates/                  Qwen 提示词模板（外置）
  pipeline/                   schema/edits/mapping/nlp/arbitrate/split/translate/srt
  glossary_engine/            课程无关引擎
  glossary_plugins/cs168/     课程插件（plugin.py + rules.yaml）
  courses.yaml                video stem → course_id
  tests/
PROJECT_ROOT/
  models/  resource/          现有，不动
  refine/<video>/             文本精修数据
  glossary/<course>/          术语表数据
```

**数据版本控制策略：生成数据不入仓** —— `refine/`、`glossary/*/materials/`、`glossary/*/term_pool.json` 由 `.gitignore` 忽略；**人工审核产物（不可再生）保留跟踪**：`glossary/*/candidates.tsv`、`glossary/*/glossary.json`。

## 4. 全局红线

| 编号    | 红线                                                         |
| ------- | ------------------------------------------------------------ |
| **R1**  | 对齐输入必须是 ASR 原文 `transcription`，禁止任何预清洗、归一化改写、术语替换 |
| **R2**  | 事实层 `full.json` 与 chunk json **只读**，禁止写入或增删字段 |
| **R3**  | 文本精修只产出**标注与补丁**，禁止改动词序列本身             |
| **R4**  | **LLM₂ 全文改写永久关闭**，禁止任何润色/重述通道             |
| **R5**  | fallback 宁缺勿错：`asr_span=null` 时 `punct_after` 留空，显示回退对齐器文本 |
| **R6**  | 所有 edit 必过校验门；被拒写 `rejected.json`，禁止静默丢弃   |
| **R7**  | cue 不跨句；原子编辑 span 不可拆分                           |
| **R8**  | 时间戳只能继承源词区间，禁止生成或插值新时间戳（仅允许 §9.4 静音延展） |
| **R9**  | 数值参数只从 `config.yaml` 读取，禁止硬编码                  |
| **R10** | Qwen 提示词必须外置 `templates/`，禁止硬编码长提示词         |
| **R11** | 现有 Stage 1–3（音频/ASR/对齐）函数签名与行为不得修改        |
| **R12** | 警告不中断：单点失败降级 + 日志，禁止终止整条管线（唯一例外：§2.2 合并断言） |

## 5. 流水线阶段与插入点

```
Stage 1 音频预处理  ┐
Stage 2 ASR         ├ 现有，不动
Stage 3 强制对齐    ┘   → full.json（事实层）
─────────────── 以下全部新增，插在 merge 之后 ───────────────
3.1 ASR↔词流映射   → annotations.json（asr_span / punct_after）
3.2 NLP-A 词级清理 → edits.json
3.3 NLP-B 断句     → sentence_id + flags.json
3.4 LLM 仲裁       → edits 追加 + sentence_id 覆写 + unresolved
3.5 渲染与切分     → cues.json + <video>.en.srt
3.6 翻译           → translation.json + zh_lines
Stage 4 SRT 写出   → <video>.srt（双语）
```

| 阶段                  | 计算资源                          |
| --------------------- | --------------------------------- |
| 3.1 / 3.2 / 3.3 / 3.5 | 纯 CPU，禁止加载任何模型          |
| 3.4 / 3.6             | Ollama HTTP，**共用一个保温窗口** |

**GPU 交接纪律**：ASR 释放 → 对齐释放 → Ollama 加载保温（3.4–3.6）→ 翻译结束**显式卸载** → 下一视频 ASR。

**Stage 4 产物声明**：打印前逐路径校验存在；结尾逐视频汇总 `<video>.en.srt` / `<video>.srt` 的实际状态。进程退出码：**0** = 当前模式期望产物全部存在；**2** = 有降级但仍有部分字幕；**1** = 没有任何字幕。非 legacy 模式期望 `en.srt + .srt` 双语，legacy 模式期望 `.srt`。

## 6. 补丁校验门

应用前逐条检查，任一不过 → 写 `rejected.json` + 警告。

| 检查          | 规则                                                         | config 键                |
| ------------- | ------------------------------------------------------------ | ------------------------ |
| 越界          | `0 ≤ i ≤ j < N`                                              | —                        |
| 不重叠        | span 排序后互不相交                                          | —                        |
| 相似度        | `replace` 新文本与原 span 文本归一化编辑距离 ≤ **0.5**；**仅 Tier A 术语豁免** | `edits.max_distance`     |
| delete 白名单 | 仅语气词 `uh/um/er/hmm/ah/eh` 与相邻重复词；**重复词白名单排除 `that`** | `edits.filler_whitelist` |
| 密度          | **只检查包含当前编辑 span 的有效滑窗**（不扫描全片无关窗口）；滑窗内普通编辑词占比 ≤ **10%**；有效窗口 w = min(density_window, N)；`reason=exact_correction` 的人工审定精确纠错豁免密度门且**不计入密度分子**，其余门照常 | `edits.max_density`      |

## 7. 术语表契约

### 7.1 schema

```json
{ "term": "MTU", "aliases": ["Maximum Transmission Unit"],
  "type": "acronym", "source": "glossary.md", "tier": "A",
  "definition": "The largest number of bits a link can transfer...",
  "zh": "MTU", "policy": "keep" }
```

`term_pool.json` 必须含 `course` / `source_repo` / `source_commit`。
`policy` ∈ `keep`（保留英文缩写）\| `translate`（译中文）。

### 7.2 Tier 权限

| Tier  | 来源                                         | 权限                                 |
| ----- | -------------------------------------------- | ------------------------------------ |
| **A** | 官方物料精确项 + 人工审核通过 + 纯大小写修正 | 自动 apply，**豁免相似度检查**       |
| **B** | 自动挖掘高分未审核                           | 自动 apply，**不豁免**，照常过全部门 |
| **C** | 灰区                                         | 只打 `glossary_ambiguous` flag，不改 |

运行期（视频管线）纠错通道另行收窄：仅 `glossary.correction_tiers`（默认 ["A"]）参与 replace/flag，Tier B/C 只保留 zh 供翻译（§7.4 flag 附加门、§13 M10 修正）。

### 7.3 插件边界

- 接口：`CoursePlugin.extract(materials_dir) -> list[Term]` **必选**；`fetch(dest) -> str` **可选**（默认返回 `"manual"`）。
- **schema 即接口**；引擎零课程知识；**运行期只读 `glossary.json`，视频管线禁止 import 任何插件**。
- 缺术语表 → 警告 + 跳过术语匹配，管线照常跑通。
- 插件发现：`glossary_plugins/<course_id>/plugin.py` 暴露 `Plugin`。
- v1 只实现 cs168 插件；**禁止预建 PDF/PPTX 通用适配器**。

### 7.4 匹配规则

| 规则         | 值                                                        |
| ------------ | --------------------------------------------------------- |
| 自动 apply   | 纯大小写恢复与 `glossary.exact_corrections` 无条件自动；普通模糊命中仅当 `glossary.fuzzy_auto_apply=true`（默认 **false**）且分数 ≥ **0.85**、术语长度 ≥ 4 字符 |
| 灰区 → flag  | **0.65–0.85**，或短术语非精确命中；默认模式下 Tier A 多词模糊命中（即使分数 ≥ 0.85）也改产 `glossary_ambiguous` 交 LLM 仲裁 |
| flag 附加门  | 归一化 Levenshtein 距离 ≤ **glossary.flag_max_distance（0.15）**，且 tier ∈ glossary.correction_tiers（默认 ["A"]）；超出/不满足一律静默（M10 修正：真错拼 conestion→congestion 为 0.059，抽检假命中 0.26–0.36） |
| 停词守卫     | `glossary.surface_stopword_guard=true`：surface 或原始命中窗口任一 token ∈ `mining.stopwords` → 不自动 replace、不产 flag，静默 no-op 并计入 `glossary_stopword_skips`（防止 "network, it's" ≈ "Network bits" 类文本破坏） |
| exact corrections | `glossary.exact_corrections` 按 casefold token 序列精确匹配，先于模糊匹配占位；产出 `source=glossary`、`reason=exact_correction` 的 Tier A replace。默认至少 2 词，禁止裸 `close`；Part 0 人工审定单 token `bissection→bisection` 例外。人工审定条目不受停词守卫与密度门限制；其余门按调用侧现有配置执行 |
| 同形归一化   | `normalize_text` 抹连字符后同形（DCTCP / DC-TCP）时，按原文 literal **完全相等优先**；归一化同形但 literal 不同**不得互相替换**。`nlp_a` 纠错与 translate 注入共用 `pipeline.edits.literal_key` / `literal_priority`，禁止两处各写一份 |
| 缩写折叠     | 匹配前 `B G P` → `BGP`                                    |
| 短缩写       | 全大写且 ≤ 4 字符 → **大小写敏感精确匹配**（`AS` ≠ `as`） |
| 纯大小写差异 | 自动 apply，不进审核队列（受停词守卫约束）                |

### 7.5 CS168 物料事实（M7 实现依据）

- 仓库 `berkeley-cs168/textbook`，分支 `main`，**必须 pin commit**。
- `glossary.md` 是 **HTML `<table>` 嵌在 md 中** + Jekyll frontmatter，**必须按 `<tr>/<td>` 解析**，md 表格解析器无效。
- 条目归一化：全大写括号→别名；`(see …)` 剥离；`/` 拆变体；非缩写括号（`Port (Logical)`）为义项标注，**普通词不参与自动纠错**；缩写从定义首句取全称。
- 章节目录：`intro/ routing/ transport/ applications/ end-to-end/ datacenter/ beyond-client-server/ wireless/ special-topics/`；**排除** `_includes/ _layouts/ _sass/ assets/`。
- md 中混有 LaTeX 命令，需额外正则捕获 `\textbf{} \textit{}`。
- **glossary.md 覆盖不全**（缺 TCP/UDP/BGP/slow start/拥塞控制/Nagle/Jacobson），**章节扫描为必需项**。

## 8. NLP ↔ LLM 接口

### 8.1 flag 类型（NLP 产出，`flags.json`）

| type                 | 触发条件                          |
| -------------------- | --------------------------------- |
| `long_run_on`        | 显示词数 > **45**；是否要求内部无句末标点由 `nlp.long_run_on_require_no_internal_punct` 控制（默认 **false**：pysbd 是句界权威，URL/缩写句点如 `facebook.com,` 不否决长句 flag） |
| `case_conflict`      | 句界后首词小写，且首词 casefold 不在 `nlp.case_conflict_allowlist`；本轮仲裁自插句界的起点经 `skip_case_conflict_at` 跳过 |
| `tiny_sentence`      | 句子 ≤ **2 词** 且以 `.` 结尾     |
| `unmapped_region`    | 区域内含 `match=fallback` 词      |
| `glossary_ambiguous` | 术语灰区命中                      |

每条含 `{type, word_span, context, evidence}`。**NLP 只标记不硬修；LLM 只仲裁被标记区域。** 轮间重建时，arbitrate 将此前轮次新插入句界的起点（`inserted idx + 1`）跨轮累积传入 `build_flags`，自己制造的句界不再产 `case_conflict`，避免 pass-2 自激调用。

### 8.2 三种输出 schema（LLM 唯一输出通道）

| flag                 | 输出                                         | 语义门                                                       |
| -------------------- | -------------------------------------------- | ------------------------------------------------------------ |
| 边界三类             | `{"sentence_ends": [141, 163]}`              | 索引在 span 内、严格递增、**新插边界两侧各 ≥ 3 词**、不切原子 span、**仅限 build_task 枚举的候选位（M10 修正；M10b 分级：候选集收窄到最高可用 §9.2 等级组 1–2 → 3 → 4，集外一律拒绝）** |
| `unmapped_region`    | `{"punct_assign": [{"idx": 201, "p": "."}]}` | `p ∈ . , ? ! ; :`                                            |
| `glossary_ambiguous` | `{"verdict": "accept"}` \| `"reject"`        | accept → edit（`source=llm`，**不豁免**，过全部门）          |

**禁止任何自由文本输出通道。** Ollama `format` 下发对应 JSON Schema；schema 保证形状，语义门由代码执行。

### 8.3 仲裁顺序与轮次

`glossary_ambiguous` → `unmapped_region` → 边界三类。**最多 2 轮**，残余写 `unresolved.json`。覆写后做确定性 `sentence_id` 全局重编号。

**超长边界 flag 细分（B）**：`build_task` 运行时调用 `assert_budget`；`long_run_on` span 词数 > `llm.max_flag_words`（默认 120）或 prompt 估算 > `llm.max_prompt_tokens` 时，按合法候选位（等级 1–2 优先）切分为多个子窗，逐窗仲裁并合并 `sentence_ends`；无合法候选位则按词边界等分 + 警告。计入 `llm/metrics.json` 的 `flag_subdivided` / `subwindow_total`。

## 9. 切分与显示约束

### 9.1 参数基线（运行时读 config.yaml）

| 项              | 值                                  | config 键                                   |
| --------------- | ----------------------------------- | ------------------------------------------- |
| 英文每行字符    | ≤ 42                                | `split.en_max_chars_per_line`               |
| 英文行数        | ≤ 2                                 | `split.en_max_lines`                        |
| 中文每行字数    | ≤ 22                                | `split.zh_max_chars_per_line`               |
| 中文行数        | 1（硬上限 2）                       | `split.zh_max_lines`                        |
| 单 cue 总行数   | ≤ 3                                 | `split.total_max_lines`                     |
| 单 cue 英文总量 | ≤ 84 字符 / ≤ 14 词                 | `split.max_chars` / `split.max_words`       |
| 英文 CPS        | ≤ 15（目标 12）                     | `split.en_cps_max` / `split.en_cps_target`  |
| 中文 CPS        | ≤ 8                                 | `split.zh_cps_max`                          |
| 时长            | 1.0s ≤ d ≤ 6.0s                     | `split.min_duration` / `split.max_duration` |
| 条间间隔        | ≥ 0.1s                              | `split.min_gap`                             |
| 尾部延展        | ≤ 0.3s，且不越过下条 `start − 0.1s` | `split.tail_pad`                            |
| 每 cue 词数     | ≥ 3（句末末条 ≥ 2）                 | `split.min_words`                           |

时长必须**同时**满足英文与中文 CPS，取更严者。

**时长上限不可满足兜底（A1/A4）**：句内 DP 在全部硬约束下无解时，仅放宽 `split.max_duration` 重解一次（字符/词数/行数/原子/不跨句全部保持），取总时长最小的可行解并计入 `metrics.duration_relaxed_sentences`；若仍无解，按单元强制切分并计入 `emergency_sentences` / `emergency_cues`，禁止抛异常终止。除事实层合并断言外，`split` 必须产出 `cues.json` / `metrics.json` / `en.srt`。

**原始单元超时长指标（A3）**：`over_duration_units` 统计原始显示单元时长 > `max_duration` 的数量，`max_unit_duration` 为最大原始单元时长；二者是 ASR 对齐事实（不可拆单元），不回写事实层，也不等同于 cue 硬指标 `overlong_cues`。

### 9.2 切点优先级

| 等级 | 位置                                           | 惩罚 |
| ---- | ---------------------------------------------- | ---- |
| 1    | 句内标点后                                     | 0    |
| 2    | 连词前 `because/so/and/but/which/that/when/if` | 1    |
| 3    | 介词短语前 `in/on/at/with/for/from/to`         | 2    |
| 4    | 任意词间（兜底）                               | 5    |

**禁止切点**：原子 span 内部、术语内部、冠词/助动词/介词与其宾语之间、否定词孤立。
**共享谓词（M10 修正）**：禁止切点判定实现为 `split.is_forbidden_cut`，cue 界（本节 DP/折行）与句界（M9 边界仲裁的候选位枚举 + 语义门）共用同一函数，禁止两处各写一份。
**等级函数（M10b）**：§9.2 等级实现为 `split.word_cut_grade`（词级输入：左词句内标点 / 右词首词），`split._cut_level`（单元级）与 `arbitrate._candidate_grade`（句界候选位）共用同一函数，禁止两处各写一份。
**句界候选分级（M10b）**：`_boundary_candidates` 分级优先——先只列等级 1–2（句内标点后 / 连接词前），为空才降级等级 3，再为空才等级 4；既有全部门（共享谓词 / 原子 / 两侧词数 / 候选位）不放宽，仅收窄候选集合；payload 每个候选标注等级（M10 实证：等级 3 位导致模型选中平庸切点 Facebook\|in、request\|from，而语义最优 1316/1356 均为等级 1）。
**质量指标**：等级 4 兜底切分占比 **< 10%**。

### 9.3 算法

句内 **DP 最小代价切分，禁止贪心**。
`cost = Σ切点惩罚 + Σcue惩罚(超长/CPS/行数/孤儿/两行不均衡)`，硬约束为 §9.1 上限 + 不跨句 + 不切原子。

**不可满足回退顺序**：严格约束 DP → 整句词数低于下限时按 ≥1 词（既有 tiny 兜底）→ **仅放宽 `max_duration`** 重解一次（A1，取总时长最小可行解）→ 按单元强制切分（A4 emergency）。只有 `max_duration` 可被放宽，上限类硬约束从不软化；emergency 物化仍必须落盘，并通过 metrics 暴露，不得让单个异常句中断整条管线。

### 9.4 时长规整（切分后统一执行）

1. 边界取首末词全局时间，零时长词经 min/max 自然跳过；全条无有效时间 → 优先并入相邻同句 cue；无同句可行邻居时跨句并入时间相邻 cue，记 R7 退化例外并计 `zero_duration_forced_merge`，禁止产出 0 秒字幕；
2. < 1.0s → 向后延展，受 `min(下条 start − min_gap, start + max_duration)` 封顶；仍不足则与相邻**同句** cue 合并；
3. **上限收敛（A2）**：时长 > 6.0s 时，`end = min(start + max_duration, 下条 start − min_gap)` 且不早于 `start + min_duration`；保持 cue 单调不重叠，计入 `duration_clamped_cues`。该步在 CPS 延展**之前**，使超长 cue 收敛后仍会被 CPS 复核；
4. CPS 达标：连续词区的字符/时长为语音固有属性，切点选择无法改变；英文/中文 CPS 通过本阶段终点静音延展达成（封顶 下条 start − min_gap 与 start + max_duration）。无可延展空间时 CPS 超限保留 + 警告并计入 `cps_over_cues`，属已知限制；
5. 尾部静音延展 `tail_pad ≤ 0.3s`，且最终时长 ≤ max_duration、不越过下条 `start − min_gap`；
6. 上限复核：**在 tail_pad 之后**执行；A2 收敛后仍 > max_duration 属异常数据，打印警告并由 `overlong_cues` 暴露；浮点 ULP 容差与规整/指标复核同式使用 `1e-9`（避免 `start + max_duration` 的 6.000000000000001 被误判）。

### 9.5 渲染规则

**显示文本 = ASR 原文切片**：cue 覆盖词 i..j → `transcription[span_i.s : span_j.e] + punct_after_j`。补丁 span 用 `edit.text` 覆盖。
空格、撇号、连字符、大小写全部由切片天然恢复，**禁止实现拼词规则**。

## 10. 翻译契约

| 项         | 规则                                                         |
| ---------- | ------------------------------------------------------------ |
| 原子性     | **同 `sentence_id` 的 cue 永不跨调用拆开**                   |
| 块大小     | 10–15 cue 或 ≤ 250 英文词，先到为准；术语注入过多时自动缩块  |
| 上下文窗口 | 前块尾 1–2 句**双语**锚 + 本块英文 + 命中术语表              |
| 术语       | 命中术语**必须**使用 `glossary.json` 的 `zh`；`policy=keep` 保留英文原文 |
| 中文风格   | 达意优先，允许省略口吃/重复/填充词；阿拉伯数字；**句末不加句号**；口语讲课语气 |
| 英文层     | **不受翻译影响，始终不动**                                   |
| 双语 SRT 行预算 | `en_lines + zh_lines ≤ split.total_max_lines`；zh 超预算时**合并全部 zh 行为一行**（禁止丢弃任何行），允许超 `split.zh_max_chars_per_line` 并计 `zh_merged_over_budget`——内容完整 > 字数预算 |

输出 schema：`{"translations": [{"cue_id": 128, "zh": "..."}]}`

**校验门**：cue_id 集合精确匹配（重复 cue_id 整块 error）→ **content_valid（A1，error）**：占位词/诊断串/无 CJK（keep 术语整串除外）拒绝 → 行数（`en_lines + zh_lines ≤ 3`，逐 cue 动态预算：英文 2 行则中文只许 1 行）→ 中文 CPS ≤ 8 → 术语命中检查 → 语言纯度（警告级）。

**压缩阶梯（禁止回退重切、禁止硬截断）**：压缩重试 ≤ 2 → 仍超且总行数允许 → 中文折 2 行 → 仍超 → 标 `unresolved` + 有效译文照常输出 + 警告。

**无效译文（A2/A3）**：content_valid / 重复 cue_id 的译文不得进入 `translation.json` 与 SRT；走 A4 单 cue 定向补译，仍无效则缓存空串、SRT 仅英文 + 警告。`missing_cues` 口径统一为 `invalid_cues = missing_empty ∪ invalid_content`，metrics 同时保留 `missing_empty` / `invalid_content` 分项。

**缺译定向补救（A4）**：主块阶梯后仍缺某个 cue_id 或该 cue 被 content_valid 判无效时，对该 cue 发单 cue 定向调用（同 §11 参数、同 schema、重试 ≤ 2）；成功写缓存，仍失败才缓存空串并计 `invalid_cues` / `unresolved`。OllamaError 块不做定向追加调用。

**句组细分（B3）**：单句组自身超过 `translate.block_max_cues` / `block_max_words` 时按 cue 边界预拆为多个子块（打破句组原子，退化例外），打印警告并计 `sentence_group_split`；子块间沿用前子块尾双语锚。

## 11. 运行时资源契约

| 项           | 值                                                           |
| ------------ | ------------------------------------------------------------ |
| 模型         | `Qwen3-4B-Instruct-2507` GGUF **Q4_K_M**，Ollama             |
| 设备         | RTX 4060 **8GB**                                             |
| `num_ctx`    | **4096，每请求 `options` 覆写**；禁止改全局设置（M10 曾升 8192；M10b 分级候选 + payload 瘦身后边界类实测 1805 token，4096/8192 同 seed 输出一致且无索引回声，回退 4096，§13） |
| 采样         | `temperature=0`，`seed` 固定；`num_predict` 仲裁 ≈ 200 / 翻译 ≈ 1500 |
| 结构化输出   | `format` 传 JSON Schema                                      |
| `keep_alive` | 仲裁与翻译期间 `"5m"` 保温                                   |
| 卸载         | 翻译结束**显式** `POST /api/generate {"keep_alive": 0}`      |
| 超时/重试    | 首次调用 timeout 120s（含冷加载）；解析失败重试 ≤ 2          |

**显存预算**：Q4 权重 ≈ 2.5GB + 4096 KV ≈ 0.6GB ≈ 3.1GB（8GB 卡内安全）。
**禁止 32k 上下文**（KV ≈ 4.5GB，会与 ASR 争抢导致 OOM 或静默 CPU offload）。

**失败审计（C）**：`llm_failed` 任务必须保留 `payload` + `raw_output`（无原文时写 `null` + `raw_output_unavailable_reason`）+ `error_detail`（错误位置/尝试次数）；翻译块 `status=error` 的审计同样保留 `raw_output` 字段与不可用原因。

## 12. 依赖与工程纪律

**依赖白名单**：`torch transformers silero-vad soundfile pysbd rapidfuzz markdown-it-py beautifulsoup4 httpx pyyaml pytest`
**禁止擅自引入**：spaCy、额外 transformers 模型、wtpsplit、任何新增重型依赖。

- Windows：一律 `pathlib`，读写显式 `encoding="utf-8"`。
- 断点续跑：产物已存在则跳过，与现有 `transcribe_chunks` / `align_chunks` 风格一致。
- 测试：协议/校验/切分/映射类**必须用 fixture 与 canned response，不依赖 GPU 与 Ollama**。
- 提交：**一个里程碑一个 commit**，禁止顺手重构无关代码，禁止跨步大改。
- 旧 `group_words_into_subtitles` 保留开关供 A/B，不得直接删除。
- 先测量再建设：M2 先出命中率统计脚本再写完整匹配器；禁止为假设场景写代码。

## 13. 变更记录

| 变更           | 原方案 → 现方案                                             |
| -------------- | ----------------------------------------------------------- |
| 精修与对齐顺序 | NLP/LLM 在对齐前 → **对齐后，只标注不改写**                 |
| 标点恢复定义   | 仅回贴标点 → **asr_span + 原文切片渲染**                    |
| NLP 层顺序     | NLP₁ 句间先 → **NLP-A 句内先，NLP-B 句间后**                |
| 术语表构建     | 人工维护 → **官方物料 + 轻量挖掘 + 快速审核（课程级插件）** |
| 相似度豁免     | 命中术语表即豁免 → **仅 Tier A 豁免**                       |
| LLM₂           | v1 默认关闭 → **永久关闭**                                  |
| 部署           | transformers 进程内 → **Ollama HTTP，num_ctx 4096**         |
| 目录           | 代码数据混放 → **代码在 asr/，数据在 PROJECT_ROOT**         |
| 密度门有效窗口 | 仅满窗生效 → **w = min(density_window, N)，短词流同样受保护** |
| 数据版本控制   | 生成数据未忽略污染提交 → **refine/ 与 glossary 生成数据忽略；candidates.tsv、glossary.json 保留跟踪** |
| 切分 DP 参数   | 代码内定 → **config split.dp_weights / split.max_fallback_cut_ratio（R9，M5）** |
| 语气词占比诊断 | 阈值硬编码 → **edits.filler_warn_ratio（R9；M3 仅告警不中断，不转移标点）** |
| CPS 达标方式   | 切分硬约束达标 → **时长规整静音延展（封顶下条 start − min_gap 与 start + max_duration）；无空间时超限保留 + 警告，属已知限制（M5 实测，§9.4 第 4 条）** |
| 切分不可满足兜底 | 无解抛异常 → **严格 DP → tiny 词数兜底 → 仅放宽 max_duration 重解一次（取总时长最小可行解，`duration_relaxed_sentences`）→ 按单元 emergency 强制切分（`emergency_sentences` / `emergency_cues`）；除事实层合并断言外必须落盘 cues/metrics/en.srt（A1/A4）** |
| 时长上限收敛 | 依赖 DP 上限“按构造不可能超时” → **规整阶段先做上限收敛 `end=min(start+max_duration, 下条 start−min_gap)` 且不早于 `start+min_duration`，在 CPS 延展前执行并计 `duration_clamped_cues`；原始事实另计 `over_duration_units` / `max_unit_duration`（A2/A3）** |
| 模糊术语默认自动通道 | fuzzy ≥ auto_apply_score 自动 replace → **`glossary.fuzzy_auto_apply=false`：Tier A 多词模糊命中改产 glossary_ambiguous 交 LLM；纯大小写恢复与 `glossary.exact_corrections` 仍自动 apply（B1/B2/B4）** |
| 术语停词守卫与 exact corrections | 仅缩写恢复查单 token stopword → **`glossary.surface_stopword_guard=true` 同时检查 surface 与原始命中窗口任一 token ∈ mining.stopwords，命中则静默 no-op + metric；新增 `glossary.exact_corrections` 按 casefold token 序列精确匹配、先于模糊占位，reason=`exact_correction`，禁止裸 close（B3/B4）** |
| long_run_on 与 case_conflict 降噪 | 长句要求内部无句末标点（URL 漏 flag）；句首小写恒 flag（自造/自插句界噪声） → **`nlp.long_run_on_require_no_internal_punct=false` 仅按显示词数 >45 判长句；`nlp.case_conflict_allowlist` 过滤常见小写句首；arbitrate pass-2 通过 `skip_case_conflict_at` 跳过自插句界起点，跨轮累积（C/D1/D2）** |
| Stage 4 产物诚实性 | 写出后直接打印路径、进程无退出码 → **打印前校验存在；结尾逐视频汇总 en.srt/.srt 实际状态；exit 0=期望产物全在，2=部分字幕/降级，1=无任何字幕；非 legacy 期望双语，legacy 期望 .srt（E）** |
| Term.policy 生命周期 | 恒枚举 → **term_pool（中间态）允许空串表示未定；glossary.json（运行期）由 validate_glossary 强制 keep\|translate。与 zh 的既有分层一致** |
| ASR 候选挖掘 OOV | 大写/频次/n-gram + OOV 字典比对 → **OOV 本期不实现（M8 卡片批准的范围简化）：大写非句首 token / 大写多词 n-gram / 单大写字母段折叠三信号 + mining.min_freq 频次阈值覆盖；ASR 小写与低频文本漏挖由 candidates.tsv 人工审核兜底** |
| 挖掘频次阈值 | 代码内定 → **config mining.min_freq = 3（R9，M8）** |
| 挖掘频次信号 | 仅大写信号 → **casefold 全量计数（大小写无关，覆盖 ASR 小写转写）；mining.stopwords（config，R9）排除英文封闭类功能词防止人审表被虚词淹没；大写证据旁路 stoplist 交人审裁决（M8）** |
| 形态/空格变体 | fuzzy ≥0.85 即自动 apply → **去空格+剥尾 s 形态键相等（networks/Network、data center/Datacenters）视为已命中不产纠错行——合法英文形态差异非 ASR 错误，运行期匹配器同规则禁止自动改写（M8）** |
| LLM 端点与译名提案参数 | 代码内定 → **llm.base_url / llm.num_predict_zh = 1200 / llm.zh_batch_size = 15 入 config（R9，M8 译名提案）；提示词外置 templates/zh_proposal.md（R10 首建）；模板须以显式「术语批次（JSON）：」标记结尾注入 {{terms}}——缺失标记时模型自造术语列表并截断（M8 实测）** |
| 运行期术语匹配范围 | §7.2 字面（A/B 自动 apply）→ **运行期自动 replace 收窄为 Tier A 且多词 surface；Tier B/C 与单词 surface 的 fuzzy 命中一律 glossary_ambiguous flag 走 §8.2 仲裁（accept → edit source=llm 过全部门）。依据：审核点 1 实测纠错候选 27/27 全为误报；单词 surface（"packed"≈"packets" 等 InDel 近邻）在无人工门下不可靠（M8 Phase 3）** |
| 运行期自动改写守卫 | 仅 fuzz ≥ auto_apply_score → **追加 §6 同式 Levenshtein 归一距离 ≤ 1−auto_apply_score（fuzz 的 InDel 度量对功能词重合过宽，实测 "this network"≈"ISP Network" 0.87 触发误替换；与相似度门同式度量收紧自洽），且窗口去空格长度 ≥ min_fuzzy_term_len（"or"≈"Core" 短窗口纯噪声）（M8 Phase 3）** |
| 运行期大小写差异 | casefold 匹配即替换（match.py 旧表述）→ **运行期 matched-no-op 不改写：显示文本是 ASR 原文切片（§9.5），大小写属 ASR 原文风格非错误（"the Router forwards" 类中句大写化即文本破坏）；翻译期 zh 命中走 casefold 不受影响；match.py 文档串同步澄清（M8 Phase 3）** |
| glossary_ambiguous 产出方 | nlp_b 恒空占位 → **由 nlp_a 术语扫描产出并分区写回 flags.json（只替换本类、保留其余 4 类；sentence_id=None，定位靠 word_span）；nlp_b 重建 4 类时对称保留本类（M8 Phase 3）** |
| 灰区 flag 密度 | 未预估 → **真实转写实测 240/1519 词（~16%），p50 分 0.69，绝大多数为功能词/中缀重合噪声（如 "can start"≈"TCP State"）；flag 为建议性产物不改文本，M10 仲裁按 evidence 分数排序优先处理高分项或批量拒绝（M8 Phase 3 实测观察，交 M10 消化）** |
| 灰区 flag 降噪 | 单一 gray_zone_low 阈值全量产 flag → **四重抑制入 config（R9，M9 Part 0）：①flag_min_score=0.75——低于此分不产 flag（0.65–0.75 命中仍匹配但静默）；②单词 surface 且 policy=translate 静默 no-op，keep（缩写/人名/品牌）单词 surface 仍可 flag；③term 词数 > max_term_words=6 或以 ? 结尾整个术语跳过匹配（章节扫描问句标题非术语）；④同 term 保留分值最高 max_occurrences_per_term=3 条、全视频截断 max_flags_per_video=80。依据：M8 实测 240 flag/1519 词 p50 0.69 绝大多数为功能词与章节标题噪声，一 flag 一调用折算 1 小时讲座上千次 LLM 调用不可扩展（M9 Part 0）** |
| 缩写大小写恢复 | 运行期大小写差异恒 no-op → **casefold 精确相等且 raw 大小写不同且 surface 全大写且 canonical term 全大写或 type=acronym 且 surface 词形 ∉ mining.stopwords 时产出 replace edit 恢复规范大写（"bgp"→"BGP"；§7.4「纯大小写差异自动 apply」的运行期落地收窄）。stopword 守卫依据：真实 glossary+真实转写实测唯一恢复命中 "am"→"AM"（Amplitude Modulation，wireless 章节扫描 Tier B）属文本破坏，功能词封闭类复用 mining.stopwords（R9）恰好拦截；"as"→"AS" 危险不存在（真实 glossary AS 为 "Autonomous System" type=term、无别名，不满足 term 级条件）；RIP/PAT/RAN 类实词全大写 term 与常见动词/名词重合为已知残余风险，交抽检兜底。非全大写 surface（别名全称如 "Maximum Transmission Unit"）与普通术语维持 no-op 禁止标题化（M9 Part 0）** |
| 仲裁标点目标词收窄 | §8.2 卡片仅 idx∈span + 白名单 → **追加两道 R5/证据派生门：目标词为 fallback 或 asr_span=None 一律拒绝（R5 宁缺勿错，fallback 词 punct_after 必空）；已有标点的位置拒绝覆写（只填空位——unmapped 区域的仲裁对象是映射丢失的标点，ASR 映射标点为可信证据）；另拒重复 idx（M9）** |
| 边界仲裁合并语义 | §8.2 未细化 → **响应 sentence_ends 为 span 内句末边界的完整终集：写入=保留、省略=删除（与后一句合并）；合并区域延伸至后一句句末，新插边界右侧词数按合并后区域计；全局最后一词的句末边界不可删除（无后句可并）；已有边界动态从当前 annotations 推导（支持同句多 flag 顺序仲裁），保留/删除不受 3 词限制（M9）** |
| 边界 3 词计数口径 | 未细化 → **按源词索引差计（含被删词）；M9 任务构造无 edits 视野，属已知简化，后续若需精确口径由 runner 传入 edits 派生的有效词表（M9）** |
| LLM 仲裁重试口径 | 未细化 → **ollama_client 仅对 HTTP 传输错误 / 响应非 JSON / 非对象响应重试 ≤ llm.max_retries（首调 timeout_first、其余 timeout_normal）；validate_response 语义门拒绝为终态不重试；跨轮次按签名 (type, word_span, evidence) 去重且未解决项不再重问（M10）** |
| 轮间重建视野 | 未细化 → **轮间 nlp_b.build_flags 重建 4 类 flag：句结构取活态 annotations（LLM 覆写生效，不重跑 pysbd），display units 沿用 render_units 磁盘视野（本轮新 accepted llm edits 与 llm punct 赋值不反映在单元文本）；无覆写（state_changed=False）时不再进位——重建必然同签名（M10）** |
| LLM 仲裁断点续跑 | 未细化 → **llm/metrics.json 存在且未 --force 时整段跳过；--force 清空 llm/tasks 旧审计后全量重裁；全部 flag 未解决（解决数=0）时不写 metrics.json 保留重试机会；写回分区幂等：edits.json/rejected.json 按 source≠"llm" 保留、本轮 llm 替换（M10）** |
| LLM 仲裁审计产物 | 未细化 → **llm/tasks/&lt;flag_id&gt;.json（flag_id={type}_{s}_{e}_{sha1(evidence)[:8]} 跨轮稳定）逐 flag 存 payload/raw_output/parsed/gate_result/applied/status；llm/unresolved.json 残余清单 + llm/spotcheck.json ≤20 条已裁决 before/after（applied 优先）；CLI 独立运行结束显式卸载模型（keep_alive=0），inference 3.4 保温供 M12 共用；指标 flag_total 按全部轮次去重签名数计（M10）** |
| glossary edit 跨句守卫 | 未细化 → **nlp_a 造 flag 早于句界（sentence_id=None 期），glossary span 可能横跨句末；accept 产出的 replace 若跨句会产生跨句原子单元令下游 cue 跨句（R7 被打破）——runner 在提交 §6 门前拒绝该 edit 入 rejected.json（edit_rejected 可人工兜底）。实测：lecture18_10min_test flag [663,664]（"control"+"Now"）无守卫时引入跨句 cue=1，加守卫后恢复 0（M10）** |
| glossary flag 通道 lev 门 | 仅自动 replace 过 lev 门 → **M10 抽检实证 8/8 glossary accept 全为假接受（"be switching"→"Packet Switching"、"data and"→"Data Plane" 等，归一化 lev 0.26–0.36；真错拼 conestion→congestion 仅 0.059）——lev 守卫（§6 同式归一距离）扩展到 flag 通道：glossary_ambiguous 仅在 lev ≤ glossary.flag_max_distance=0.15（R9，入 config + 基线测试）时产生；同时纠错通道 Tier 限定 glossary.correction_tiers=["A"]（R9）：Tier B/C 只保留 zh 供翻译，不产 flag、不产 replace（含缩写大小写恢复通道）；arbitrate_glossary.md 模板收紧（窗口构成合语法英文 → reject、不确定 → reject，few-shot 用真实反例 be switching/data being）（M10 修正）** |
| 边界候选位门 | §9.2 禁止切点仅约束 cue 界 → **M10 抽检实证 2/2 边界 accept 为 §9.2 违规切点（"can can\|take" 助动词后、"as high as\|fifteen" 介词后）——禁止切点判定抽为共享谓词 split.is_forbidden_cut（句界与 cue 界同一函数，禁止两处各写一份）；边界类 build_task 只枚举合法新增候选位（_boundary_candidates：共享谓词 + 不切原子 + 最大视野两侧 ≥ min_new_sentence_words）并编号入 payload；validate_response 新增候选位门（新插边界集外一律拒绝，既有门全部保留）；arbitrate_boundary.md 同步收紧（只能从候选位中选，few-shot 增真实反例；规则 6 按 flag_type 分支——long_run_on 通常需切分且右句首词应为连接词/主语、tiny_sentence 保持独立碎句、case_conflict 通常保留；示例四由"合并碎句"改为"保留碎句"正例）（M10 修正）。M10b 续收窄：候选分级优先（先列 §9.2 等级 1–2，为空降级 3、再为空 4，等级函数 split.word_cut_grade 与 _cut_level 共用）；候选 payload 瘦身（每项仅 no/idx/切点前词含句内标点/切点后词/level，不重复整句上下文）+ boundary 类 compact 注入；模板压到 2 条示例（反例 + 保留示例保持末位）。实测 lecture18：候选 39 → 4 项（1316/1323/1356/1361，等级 1×3 + 2×1），prompt 10.5K → 3.3K 字符、2495 → **1805 token**（prompt_eval_count 实测）；模型恰选两个等级 1 切点 1316(quantification,\|Facebook)/1356(center,\|and)，Facebook\|in、request\|from、mentioned\|that 全部不再出现** |
| llm.num_ctx | 4096 → **8192**（M10 修正）：候选集 payload 使边界类提示词约 10.5K 字符超出 4096 token 窗口，指令被截断后模型退化为无界索引回声（温度 0 确定性复现，json_decode_error 于 char ≈212 截断）；实测同提示词 4096 输出回声、8192 输出干净可解析。属仲裁容量适配，不涉及任何守卫/阈值放宽。**M10b 回退 4096**：候选分级 + payload 瘦身后边界类真实 prompt（prompt_eval_count）**1805 token**，4096/8192 同 seed 同输出（`{"sentence_ends": [1316, 1356, 1373]}`，干净可解析、无回声），显存 ≈3.1GB——根因确系候选集过宽 + payload 臃肿而非窗口不足 |
| llm.max_prompt_tokens | 新增 **2400**（Part 0 防复发 guard，R9）：M10a 实证候选枚举可使 prompt 膨胀至 10512 字符顶穿窗口（模型退化索引回声）→ 引入 `pipeline/payload.py`：`estimate_tokens`（无 tokenizer 依赖的保守估算，CJK 含标点 1.0 token/字 + 其余 2.5 字符/token，校准 M10b 实测 1805 真实 token → 估算 ≈2000）+ `assert_budget`；边界仲裁 prompt 回归测试断言真实形态 fixture（62 词长句 + 等级候选 + compact 注入）字符数 ≤ max_prompt_tokens×2.5（结构性膨胀 tripwire，M10a 的 10512 字符形态必然失败）且估算 token ≤ 2400；M11/M12 翻译块预算复用同一估算 |
| 术语命中斜杠语义 | 别名命中继承术语完整 zh → **术语 zh 含 "/"（如「主机/终端系统」「数据包/分组」）时命中任一斜杠分量即通过——斜杠 zh 本为并列变体，别名命中继承完整串属数据语义误用（实测逼模型把"主机"写成完整串，7 cue 误拒）；非斜杠术语判定不变，term_hit 不降级（M12 修单 A）** |
| 翻译数词规则与流量术语 | 模板仅"数字用阿拉伯数字"一句 → **translate.md 显式数词示例（five twenty one→521 / fifteen hundred→1500 / two thousand→2000）+ translate_validate 新增 zh_numeral 警告门（连续中文数字串 ≥3 字符，不硬拒避免误伤"一个/两种"）；glossary 补 north-south traffic→南北向流量 / east-west traffic→东西向流量（tier A、source manual:supplement、人工确认译名，543→545）；压缩反馈模板增"必须出现的译名"清单段（术语违规 cue 逐条列译名，B/C/D 修单）** |
| 术语命中空白归一 | 规定译名与实际译文按原串 substring → **双方先去除全部空白字符再判定；Clos网络≡Clos 网络、TCP首部≡TCP 首部，`term_zh` 与 `term_keep` 同规则；真漏译仍拒（A1）** |
| Layers 译名 | `Layers` 的 zh 由「层次」→ **「层」**：边缘层/汇聚层/核心层是标准网络译法，避免“边缘层次”；tier=A、source 不变（A2） |
| exact_correction 密度豁免 | 密度门对所有 edit 生效 → **`reason=exact_correction` 的人工审定精确串替换豁免 `edits.max_density`，且不计入密度分子（accepted 但不进入普通编辑索引）；其余门保留。修复 cue 633 同句三处 close networks 只改前两处造成的句内不一致（A3/D）** |
| bissection 单 token 精确纠错 | exact corrections 仅允许多词 → **人工审定 `bissection→bisection` 单 token 例外；全量 32 处系统性多 s，替换零风险；仍先于模糊匹配、密度门豁免（Part 0）** |
| manual:supplement 合并 | compile 只读 term_pool + candidates → **必须并入既有 glossary.json 的 `source=manual:supplement` 条目（缺失补回，同名去重）；zh/policy 优先级：既有 glossary 值 > zh_review 提案，对全部 source 生效（不限于 manual:supplement）；zh_compile --force 遇差异时保留既有值并在 zh_review 标 `preserved_manual`；补回 north-south / east-west traffic，术语总数 553（Part 0；B：priority 扩展到全部 source）** |
| 术语同形归一化 | `normalize_text` 抹连字符导致 DCTCP 与 DC-TCP 归一为同一 surface，首条吞并 → **surface 去重键改为 (joined, literal)，`nlp_a` 纠错与 translate 注入共用 `pipeline.edits.literal_key` / `literal_priority`，按原文 literal 完全相等优先选术语；归一化同形但 literal 不同不得互相替换，DCTCP / DC-TCP 各自命中自身（B/Part C 回归）** |
| 缺译定向补救 | 缺 cue_id 一律缓存空串 → **主块压缩阶梯后逐缺失 cue 发单 cue 定向调用（同 §11 参数/同 schema/重试 ≤ 2），成功写缓存，仍失败才空串 + unresolved；禁止无限重试（A4）** |
| 零时长 cue 归并 | 无同句邻居时保留 0 秒 cue → **优先同句；无同句可行邻居时跨句并入时间相邻 cue，记 R7 退化例外 + `zero_duration_forced_merge`，禁止产出 0 秒字幕（A5）** |
| 阶段计时与轮次标识 | 仅 arbitrate/translate 有耗时 → **mapping/nlp_a/nlp_b 写各自 `metrics.json`（含 `elapsed_seconds`），split 的 `metrics.json` 增 `elapsed_seconds`；split/translate 增 `run_id` 时间戳（A6）** |
| 密度门局部窗口 | 扫描全片任意有效滑窗取最大 → **只检查包含当前编辑 span 的滑窗；远处密集簇不得拦住无关位置的编辑，本地密集仍拦；span 长于窗口时退化为相交窗口（C）** |
| 双语 SRT 行预算 | en2+zh2 截显仅保留前 1 行 → **合并全部 zh 行为一行（禁止丢弃任何行），允许超 `split.zh_max_chars_per_line`，打印合并提示并计 `zh_merged_over_budget`；内容完整 > 字数预算（A/§10）** |
| Stage 4 中间文案 | 无条件声称 en.srt 已由 split 产出 → **按 `en_path.exists()` 条件输出；缺失时打印警告，最终退出码仍由磁盘事实汇总（E1）** |
| mapping --force 清空 sentence_id | 静默重建 annotations.json → **执行前显著警告：--force 会清空全部 sentence_id，执行后必须重跑 nlp_b / arbitrate / split / translate（E2 footgun）** |
| 译文内容有效性 | 非空串即视为有效 → **新增 error 级 `content_valid`：占位词整串、诊断串、无 CJK（keep 术语整串除外）拒绝；重复 cue_id 整块 error；无效译文不得进入 translation.json/SRT，走 A4 定向补译，仍失败缓存空串（A1/A2/A3）** |
| 缺译指标口径 | `missing_cues` 仅查空串 → **统一为 `invalid_cues = missing_empty ∪ invalid_content`；metrics 保留 `missing_empty` / `invalid_content` 分项，SRT 无效 cue 仅英文 + 警告（A3）** |
| 边界 payload 运行时门 | `assert_budget` 仅存在于测试 → **`build_task` 运行时调用；`llm.max_flag_words`（默认 120）或 prompt 超预算时按合法候选位细分 long_run_on，逐窗合并 sentence_ends，计 `flag_subdivided` / `subwindow_total`，无候选位等分 + 警告（B1/B2）** |
| 翻译句组原子退化 | 单句组超限仍整组独占超预算 → **按 cue 边界预拆子块，破原子作为退化例外，计 `sentence_group_split` + 警告；子块沿用前块尾双语锚（B3）** |
| LLM 失败审计 | llm_failed 的 raw_output 丢弃 → **异常路径先写 `raw_output`（无则 null + `raw_output_unavailable_reason`）+ `error_detail`（错误位置/尝试次数）；翻译 error 块同样保留 raw_output 字段（C1/C2）** |
| split tail_pad 与上限复核顺序 | 上限复核在 tail_pad 前，浮点 ULP 误计超长 → **tail_pad 后再复核；规整/指标统一 `1e-9` ULP 容差，lecture21 cue 2 的 6.000000000000001s 不再计 overlong（D1/D2）** |
