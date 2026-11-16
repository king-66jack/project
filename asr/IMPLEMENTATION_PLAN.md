# IMPLEMENTATION_PLAN.md — 实施计划

> 配套契约：`ARCHITECTURE.md`（红线 R1–R12，每次会话必读）。
> 本文件只管"现在做哪一步"。契约与本文件冲突时，以 ARCHITECTURE.md 为准。

## 0. Codex 会话规则

1. 会话开始：读 `ARCHITECTURE.md` 全文 → 读本文件 → 在 §3 进度表找到**第一个未勾选**的里程碑 → **只做该里程碑**。
2. 禁止跳步、禁止并行多步、禁止顺手重构无关代码。
3. 完成定义（DoD）：验收命令全部通过 → 用卡片给定的 commit 文案提交 → 勾选进度表 → 输出完成报告 → **停止**。
4. 完成报告格式：改动文件清单 / 验收输出摘要 / 与契约的偏差（应为无）/ 对下一步的建议（仅建议，不执行）。
5. **⚠ 人工审核点必须停下等待用户**，禁止自我批准审核表。
6. 验收失败：只修本里程碑代码；**禁止删除或弱化测试来通过验收**；若认为契约本身有误，停下报告用户，走 ARCHITECTURE §13 变更流程。
7. 契约未覆盖的歧义：停下提问，禁止猜测。

## 1. 环境前提（M0 核对）

- Windows + Python 虚拟环境；`ffmpeg` 在 PATH；现有管线已能产出 `resource/alignment/<video>/full.json` 与 chunk json。
- Ollama 服务运行中；`ollama list` 确认 Qwen3-4B-Instruct-2507 的 **Q4_K_M** tag（M8/M10/M12 才需要）。
- 所有命令在 `asr/` 目录执行；`<video>` 为实际视频文件名（不含扩展名）占位符。
- 代码在 `asr/`，数据在 `PROJECT_ROOT`（ARCHITECTURE §3）。

## 2. 里程碑总表

| M    | 内容                         | 依赖  | Ollama | 人工点 | 阶段产物                   |
| ---- | ---------------------------- | ----- | ------ | ------ | -------------------------- |
| M0   | 契约文档入仓（人工）         | —     | —      | —      | 两份文档                   |
| M1   | 数据契约 + config + 补丁引擎 | M0    | —      | —      | 校验门单测                 |
| M2   | ASR↔词流映射                 | M1    | —      | —      | **带标点英文 SRT（预览）** |
| M3   | NLP-A 词级清理               | M1    | —      | —      | edits.json                 |
| M4   | NLP-B 断句 + flags           | M2,M3 | —      | —      | sentence_id + flags.json   |
| M5   | 渲染 + DP 切分 + 时长        | M1–M4 | —      | —      | **en.srt（语义完整）**     |
| M6   | glossary 引擎                | M1    | —      | —      | null/fake course 测试      |
| M7   | cs168 插件                   | M6    | —      | —      | term_pool.json             |
| M8   | 挖掘 + 审核 + 译名编译       | M7    | ✅      | ⚠×2    | glossary.json（zh/policy） |
| M9   | 仲裁协议 + 校验              | M4    | —      | —      | 协议单测（canned）         |
| M10  | Ollama 仲裁 runner           | M9    | ✅      | 抽检   | flag 解决率报告            |
| M11  | 翻译块 + 校验                | M5,M8 | —      | —      | 块构造单测（canned）       |
| M12  | 翻译 runner + 双语 SRT       | M11   | ✅      | 抽检   | **最终双语 .srt**          |

## 3. 进度勾选表

- [ ] M0 契约文档入仓（人工）
- [x] M1 数据契约 + config + 补丁引擎
- [x] M2 ASR↔词流映射
- [x] M3 NLP-A 词级清理
- [x] M4 NLP-B 断句 + flags
- [x] M5 渲染 + DP 切分 + 时长
- [x] M6 glossary 引擎
- [x] M7 cs168 插件
- [x] M8 挖掘 + 审核 + 译名编译
- [ ] M9 仲裁协议 + 校验
- [ ] M10 Ollama 仲裁 runner
- [ ] M11 翻译块 + 校验
- [ ] M12 翻译 runner + 双语 SRT

## 4. 里程碑卡片

### M0 开工准备（人工，不交给 Codex）
- 保存 ARCHITECTURE.md 与本文件到 `asr/`；核对 §1 环境前提。
- 验收：`git log` 可见提交。
- commit：`docs: M0 architecture contract and implementation plan`

### M1 数据契约 + config + 补丁引擎
- 目标：建立后续所有模块共用的 schema、配置与补丁引擎。
- 交付：
  - `pipeline/__init__.py`、`pipeline/schema.py`（Term/Annotation/Edit/Cue dataclass + 校验）
  - `pipeline/config.py` + `config.yaml`（全部基线参数，键名按 ARCHITECTURE §6/§7.4/§8.1/§9.1/§10/§11）
  - `pipeline/edits.py`（validate_edits / apply_edits / rejected.json 记录）
  - `courses.yaml`（cs168 映射，视频列表留占位由用户填写）
  - `tests/test_schema.py`、`tests/test_edits.py`、`tests/test_config_baseline.py`
- 约束：R2/R3/R6/R9；校验门按 §6；apply_edits 为纯函数，不写事实层。
- 禁止：实现 NLP/LLM/映射逻辑；修改 inference.py；白名单外依赖。
- 验收：
  ```
  pip install pysbd rapidfuzz markdown-it-py beautifulsoup4 httpx pyyaml pytest
  python -m pytest tests/test_schema.py tests/test_edits.py tests/test_config_baseline.py -v
  ```
  期望：全过。覆盖越界/重叠/相似度/白名单（that that 不删）/密度/Tier A 豁免/rejected 记录；config 与 ARCHITECTURE 基线逐项一致。
- commit：`feat(pipeline): M1 data schema, config baseline and edit engine with validation gates`

### M2 ASR↔词流映射
- 目标：把 ASR 标点/大小写/撇号/连字符恢复到词流。
- **先测量再建设**：先交付 `scripts/mapping_stats.py` 对现有 chunk json 跑快路径命中率；**命中率 < 95% 时停下报告**，再继续完整实现。
- 交付：`pipeline/mapping.py`（字符流归一 + 双指针快路径 + difflib 慢路径 + fallback）、`scripts/mapping_stats.py`、`scripts/preview_srt.py`（仅验证用：gap-aware 合并 + 复用旧 group_words/write_srt；正式渲染器在 M5，不得被管线引用）、`tests/test_mapping.py`、CLI `python -m pipeline.mapping --video <video>`。
- 产物：`refine/<video>/chunks/*.json` + `annotations.json`（sentence_id 留空）+ stats。
- 约束：R2/R5；合并断言（长度 + 逐项 text）失败即报错；fallback > 1% 警告。
- 禁止：修改事实层；猜测标点；实现断句。
- 验收：
  ```
  python scripts/mapping_stats.py --video <video>
  python -m pipeline.mapping --video <video>
  python -m pytest tests/test_mapping.py -v
  python scripts/preview_srt.py --video <video>
  ```
  期望：命中率报告（快路径预期 ≈100%）；单测覆盖缩写/连字符/数字/失配/fallback；预览 SRT 含标点与大小写，词数不少于旧版。
- commit：`feat(pipeline): M2 ASR-to-word mapping with punctuation restoration`

### M3 NLP-A 词级清理
- 目标：语气词与相邻重复 → delete edits。
- 交付：`pipeline/nlp_a.py`（filler/dedup 规则 + glossary 匹配接口预留：缺表 → 警告跳过）、`tests/test_nlp_a.py`、CLI。
- 约束：白名单读 config；重复词排除 that；edits 过 M1 校验门；source="nlp"。
- 禁止：实现术语模糊匹配（M8）；断句。
- 验收：
  ```
  python -m pytest tests/test_nlp_a.py -v
  python -m pipeline.nlp_a --video <video>
  ```
  期望：um 删 / that that 保留 / the the 删 / 密度门生效；产出 edits.json。
- commit：`feat(pipeline): M3 NLP-A filler and duplication cleanup`

### M4 NLP-B 断句 + flags
- 目标：句子边界 + 疑难标记。
- 交付：`pipeline/nlp_b.py`（pysbd + config 扩展缩写表 + 显示单元序列断句 + sentence_id 回写 + 5 类 flag）、`tests/test_nlp_b.py`、CLI。
- 约束：在清理后的显示文本上断句；被删词 sentence_id 继承后一显示词（句尾继承前一）；句界不切原子 span；flag 触发条件按 §8.1。
- 禁止：硬修标点错误（只标记）；调用 LLM。
- 验收：
  ```
  python -m pytest tests/test_nlp_b.py -v
  python -m pipeline.nlp_b --video <video>
  ```
  期望：Dr. Smith / U.S. / e.g. / 3.14 / J. R. Oppenheimer 不误切；无句号长段 → long_run_on；句界后小写 → case_conflict；产出 sentence_id + flags.json。
- commit：`feat(pipeline): M4 NLP-B sentence boundaries and flags`

### M5 渲染 + DP 切分 + 时长
- 目标：语义完整的英文字幕 en.srt。
- 交付：`pipeline/split.py`（句内 DP + 折行 + 时长规整）、`pipeline/metrics.py`、`tests/test_split.py`；inference.py 接线 3.1/3.2/3.3/3.5（config 开关 `pipeline.use_legacy_grouping` 保留旧路径）。
- 产物：`refine/<video>/cues.json` + `resource/subtitle/<video>.en.srt` + 指标报告。
- 约束：ARCHITECTURE §9 全部；R7/R8；**DP 禁止贪心**；兜底切分 < 10%，超长条数 0。
- 禁止：删除旧 group_words；修改 Stage 1–3；翻译。
- 验收：
  ```
  python -m pytest tests/test_render.py tests/test_split.py -v
  python -m pipeline.split --video <video>
  ```
  期望：原子 span 不拆 / cue 不跨句 / 孤儿词 / 时长边界 / CPS 单测全过；en.srt 产出且指标达标；新旧 SRT 可 A/B 并存。
- commit：`feat(pipeline): M5 slice rendering, DP segmentation and en.srt`

### M6 glossary 引擎
- 目标：课程无关的术语表框架。
- 交付：`glossary_engine/schema.py`（复用 pipeline.schema.Term）、`glossary_engine/base.py`、`glossary_engine/loader.py`（importlib 约定发现）、`glossary_engine/build.py`（CLI：--course --step）、`tests/test_glossary_engine.py`（fake plugin + null course）。
- 约束：§7.3 插件边界；引擎零课程知识。
- 禁止：cs168 逻辑；PDF/PPTX 适配器。
- 验收：
  ```
  python -m pytest tests/test_glossary_engine.py -v
  python -m glossary_engine.build --course fake --step extract
  ```
  期望：fake plugin 产出合法 term_pool；缺术语表时管线警告并跑通。
- commit：`feat(glossary): M6 course-agnostic engine and plugin loader`

### M7 cs168 插件
- 目标：教材 → term_pool.json。
- 交付：`glossary_plugins/cs168/plugin.py`（fetch：clone --depth 1 + pin commit；extract：glossary.md HTML 表格解析 + 条目归一化 + 章节扫描）、`glossary_plugins/cs168/rules.yaml`、`tests/fixtures/cs168/`（离线样例）、`tests/test_cs168_plugin.py`。
- 约束：§7.5 全部事实；term_pool 含 source_commit；**测试不依赖网络**。
- 禁止：用 md 表格解析器解析 glossary.md；扫描 _includes/_layouts/_sass/assets；生成 zh（M8）。
- 验收：
  ```
  python -m pytest tests/test_cs168_plugin.py -v
  python -m glossary_engine.build --course cs168 --step fetch
  python -m glossary_engine.build --course cs168 --step extract
  ```
  期望：MTU/TTL 括号别名、(see …) 剥离、斜杠变体、Port 义项、缩写定义首句展开、\textbf 捕获单测全过；term_pool.json 产出。
- commit：`feat(glossary): M7 CS168 plugin with glossary and chapter extraction`

### M8 挖掘 + 审核 + 译名编译 ⚠ 人工审核 ×2
- 目标：glossary.json（tier/zh/policy）并接入 NLP-A。
- 交付：`glossary_engine/mine.py`（大写/OOV/频次/n-gram）、`glossary_engine/match.py`（交叉匹配 + 阈值 + 缩写折叠 + 短缩写大小写敏感）、`glossary_engine/review.py`（candidates.tsv 生成/编译）、`glossary_engine/zh_compile.py`（Ollama 批量提案 zh/policy → 审核表）、NLP-A 术语匹配实现（填 M3 预留）、`tests/test_mine_match.py`。
- 流程：mine → match → candidates.tsv → **⚠ 停，等人工填 y/n** → compile → zh 提案 → **⚠ 停，等人工审译名** → glossary.json → 接入 NLP-A → 重跑 nlp_a/nlp_b 刷新 edits 与 flags。
- 约束：Tier 权限 §7.2；Ollama 参数 §11；纯大小写差异自动 apply 免审。
- 禁止：自我批准审核表；跳过人工点。
- 验收：
  ```
  python -m pytest tests/test_mine_match.py -v
  python -m glossary_engine.build --course cs168 --step compile
  python -m pipeline.nlp_a --video <video>
  ```
  期望：阈值/灰区/折叠/AS≠as 单测全过；人工审核后 glossary.json 含 tier/zh/policy；NLP-A 产出 glossary edits；null course 仍跑通。
- commit：`feat(glossary): M8 candidate mining, review pipeline and zh compilation`

### M9 仲裁协议 + 校验（无模型）
- 目标：三 schema + 任务构造 + 语义门。
- 交付：`pipeline/schemas/{sentence_ends,punct_assign,verdict}.json`、`pipeline/arbitrate.py`（task builder + validators + 覆写应用 + sentence_id 重编号）、`templates/arbitrate_*.md`（3 类模板含 few-shot）、`tests/test_arbitrate_protocol.py`（canned response）。
- 约束：§8.2 语义门；R10 模板外置。
- 禁止：HTTP 调用；自由文本通道。
- 验收：
  ```
  python -m pytest tests/test_arbitrate_protocol.py -v
  ```
  期望：越界索引/非递增/新边界两侧 <3 词/切原子 span/标点白名单外字符 全部被拒；verdict=accept 生成的 edit 过 M1 全部门。
- commit：`feat(pipeline): M9 arbitration protocol, task builder and validators`

### M10 Ollama 仲裁 runner
- 目标：flag 仲裁端到端。
- 交付：`pipeline/ollama_client.py`（format=schema / options / keep_alive / timeout / retry≤2 / unload）、runner CLI（顺序 §8.3、≤2 轮、审计 llm/tasks/、unresolved.json、指标）、inference.py 插入 3.4。
- 约束：§11 全部；num_ctx=4096 每请求覆写；阶段末显式卸载。
- 禁止：升 num_ctx；改 Ollama 全局设置。
- 验收：
  ```
  python -m pytest tests/test_arbitrate_protocol.py -v
  python -m pipeline.arbitrate --video <video>
  ollama ps
  ```
  期望：flag 解决率报告 + 20 条抽检清单（交人工抽检）；运行结束后 `ollama ps` 无该模型；审计文件完整。
- commit：`feat(pipeline): M10 Ollama arbitration runner with audit and unload`

### M11 翻译块 + 校验（无模型）
- 目标：块构造 + 术语注入 + 校验。
- 交付：`pipeline/translate_blocks.py`（句组原子 / 10–15 cue 或 ≤250 词 / 术语多自动缩块 / 前块尾双语锚）、`pipeline/translate_validate.py`（cue_id 集合 / 逐 cue 动态行数预算 / 中文 CPS / 术语命中 / 语言纯度）、`templates/translate.md`、`tests/test_translate_blocks.py`（canned）。
- 约束：§10。
- 禁止：HTTP；拆散句组。
- 验收：
  ```
  python -m pytest tests/test_translate_blocks.py -v
  ```
  期望：句组不跨块 / 块大小与缩块 / 英文 2 行 → 中文只许 1 行 / 术语缺失被检出。
- commit：`feat(pipeline): M11 translation block builder and validators`

### M12 翻译 runner + 双语 SRT
- 目标：最终双语产物。
- 交付：翻译 runner CLI（窗口锚 / 压缩阶梯 / translation.json 缓存 / blocks 审计 / 指标）、`pipeline/srt.py`（write_bilingual_srt，旧 write_srt 不动）、inference.py 接线 3.6 + Stage 4 双语输出 + 翻译结束显式卸载、`tests/test_srt_bilingual.py`。
- 约束：§10 压缩阶梯（禁止回退重切、禁止硬截断）；§11 卸载；R11。
- 禁止：修改英文层；回退重切。
- 验收：
  ```
  python -m pytest tests/test_srt_bilingual.py -v
  python -m pipeline.translate --video <video>
  ollama ps
  ```
  期望：`<video>.srt` 结构校验通过（总行数 ≤3 / 时间单调 / cue 数与 en.srt 一致 / 无空译）；术语命中率报告 + 20 条抽检；`ollama ps` 已卸载；重跑命中缓存跳过已译块。
- commit：`feat(pipeline): M12 translation runner and bilingual SRT output`

## 5. 价值交付线

- M2：带标点、带大小写的英文字幕（预览）——原始问题 1 解决。
- M5：语义完整的 en.srt——原始问题 2 解决，可独立使用。
- M8：术语纠错与统一生效。
- M10：疑难区域仲裁生效，残余清单可人工兜底。
- M12：最终双语 SRT——项目目标达成。

## 6. 变更记录

| 版本 | 变更                                     |
| ---- | ---------------------------------------- |
| v1.0 | 初版：M0–M12，与 ARCHITECTURE.md v1 对齐 |
| M4a  | M4a 切片渲染提前，NLP-B 改吃标点恢复文本；M5 移除 render 交付 |
| M5   | M5 提交文案定为 DP 切分 + 时长规整 + en.srt（render 已属 M4a）；CPS 由 DP 硬约束改为时长规整静音延展达标（实测词时间紧凑，原始 CPS 无解），残余计入 metrics.cps_over_cues |