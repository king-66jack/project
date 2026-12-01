# T-033 翻译数字覆盖语义与行宽预算切分

> 2026-11-30 Lead 批准（依据 debugger 对 job `20261130021529-ab9640a6` 的诊断，结论不推翻）。状态：TODO；依赖 T-030 收口后串行。

- **ID**：T-033
- **标题**：数字门改“检测告警、不阻断”覆盖语义（Lead 2026-11-30 勘误）；单元切分行宽硬预算与显式长度预算失败码；重试提示带字数上限
- **负责 agent**：pipeline（实现）；正式测试归 verify
- **改动边界**：只改 `pipeline/asr/pipeline/semantic_units.py`、`pipeline/asr/pipeline/translate.py`、`pipeline/asr/pipeline/translate_validate.py` 三文件内的数字门（改为告警）、`translate/` 同目录 `warnings.json` 审计写入、切点分配、重试反馈与预算口径复用；不得改 `pipeline/asr/config.yaml` 键名/阈值、`pipeline/asr/templates/`、Stage1、`pipeline/subtitle_to_audio.py`、Compress、Render、`server/`、`web/`、`tests/`、环境或 lock。
- **依赖**：T-027 DONE 基线 + T-030 DONE（数字多重集、术语/字面锚源序门、`demoted_anchors`）。本卡只在其上收窄，不推翻 T-030 任何已冻结结论。
- **输入（4 项）**：`docs/SPEC.md` §5/§6；`docs/DESIGN.md` §5.12（含 2026-11-30 增补）/§5.10；`pipeline/asr/pipeline/semantic_units.py`（`_match_number_occurrences` 约 :466-503、弱量词表 :271-275、`_allocate_boundary`/`_adjust_cut`/`_ratio_boundaries`/`map_unit_to_cues` 约 :547-838）；`pipeline/asr/pipeline/translate.py`（`_compress_feedback` 约 :138-151）与 `pipeline/asr/pipeline/translate_validate.py`（`_fold_fragment` 约 :426-449、`_cue_check_violations` 约 :250-305）。
- **状态**：TODO

## 背景（已由 debugger 定性，不得推翻）

T-030 后 30s 样例 `unit_0003`（`source_cue_ids=[4,5,6,7]`，英文问答含冠词 `a CDA talk`）三连败，`work/asr/refine/lecture20_30s/translate/failure.json` 显示两类根因：

1. 数字门过严：源 `['1','1']`、译 `['1','1','1']`，第三个 `一` 是 `a CDA talk → 一场CDA讲座` 的冠词译法，现按多重集相等判 `number_sequence` 失败，属误杀。→ Lead 2026-11-30 决定“可以检测但不拦”，本卡据此改为告警落审计。
2. 切分器不感知行宽：`split.zh_max_chars_per_line=22`（`pipeline/asr/config.yaml:61`），`translate_validate.py:299` 按行校验；`map_unit_to_cues` 在 85 字 / 4 cue 下切出 21/29/10/25，超宽段直接失败。

## 冻结契约

1. **数字校验改“检测告警、不阻断”（Lead 2026-11-30 原文“可以检测但不拦”），2026-12-01 勘误统一三类口径**：对每个规范化值 `v` 仍做多重集比较，但结果**只生成告警**——不抛 `TranslationError`、不置 `number_sequence` 失败、不触发重试、不中断该单元与作业；译文照常进入后续映射/审计。判定口径固定三类（`type` 字段，供前端标黄与审计），**按以下顺序取首个命中，同一 `v` 只出一条**：
   - `missing`：`源[v] > 0 且 译[v] == 0`（值完全缺失）；
   - `extra`：`译[v] > 源[v]`（**译方多余一律记 extra，含 `源[v] == 0` 与 `源[v] > 0` 两种情形**，不因两侧都有就改判 `count`）；
   - `count`：`源[v] > 0 且 0 < 译[v] < 源[v]`（译方同值次数**少于**源）。
   三类可同单元并存。**本节与验收 1 的口径以本节为唯一准绳**：`源 ['1','1']` / `译 ['1','1','1']`（或 `['1','1','一场']`）一律 `extra`、`source_count=2`、`translated_count=3`，不再是 `count`。
2. **告警内容与弱量词口径**：`extra` 命中项若为“裸`一` + 弱量词”，沿用文件内既有 `weak` 标记与 `_ZH_SINGULAR_CLASSIFIERS`（约 :271-275）仅作**信息标注** `singular_article=true`，不改变告警存在与否、不作放行凭据；**不新增、不扩充量词表**。`missing`/`count` 无此标注。多余数字一律记录，不区分“弱/非弱”而吞掉（如多出`三`、多出`一百`同样写入告警）。
3. **审计落盘（本卡采用 `warnings.json`）**：与 `translate/` 产物同目录（如 `<job>/work/asr/refine/<id>/translate/warnings.json`），按 attempt 追加、确定性排序，结构固定为：
   `{"schema_version":1,"generated_at":"<iso8601>","unit_id":"unit_0003","items":[{"attempt":2,"type":"extra|missing|count","value":"1","source_count":2,"translated_count":3,"source_sequence":["1","1"],"translated_sequence":["1","1","1"],"hits":["一"],"singular_article":true}]}`
   其中 `value` 为规范化值、`source_sequence`/`translated_sequence` 为该单元规范化后的数字序列、`hits` 为命中片段原文。**`unit_id` 规则（2026-12-01 勘误）**：告警条目必须能追溯到单元——单单元写入时顶层 `unit_id` 即该单元（如上例），各 `items` 共用；多单元批量写入时顶层 `unit_id` 可为 `null`、每个 item 各自带 `unit_id`。两种形态以实现为准，本卡不额外强约束形状，但**不得出现无任何 `unit_id` 的告警**。不新增作业状态、不改 `failure.json` 语义、不改 `translate.compress_max_retries`。
4. **锚与回映射不变**：数字位置锚仍只对 `min(源次数, 译次数)` 配对（同值第 k 对第 k），多余项不产生锚、不参与锚序；术语/字面锚的源序与次数硬门、`demoted_anchors` 降级、`mapping_algorithm` 取值、`SEMANTIC_SCHEMA_VERSION`、`contract_fingerprint` 参与字段全部不变。
5. **行宽预算仍是切分硬约束**：每段（一个源 cue 的译文片段）可用行数沿用 `_fold_fragment` 既有口径——`en_lines==2 → 1` 行、`en_lines==1 → 2` 行、其余 `0` 行，并按 `split.total_max_lines` 取小；每行上限 `split.zh_max_chars_per_line`（22）。令 `cap_c = 可用行数_c × 22`，要求每段 `_visible(片段) ≤ cap_c`，且仍满足每段非空、切点严格递增、不切断 ASCII 专名（`_splits_ascii_word`）。**总字数 ≤ Σ cap_c 时必须切出全部合法段**（不可行只可能是单段/单 cue 结构性放不下）。
6. **切点分配顺序**：先按现有语义/术语/提示锚与源 token 边界投影求出确定初值，再**二次均衡**——从超 `cap_c` 的段向相邻有余量的段按确定性规则平移边界（优先保留锚内部不被切开、优先标点/空白边界、同分歧取靠前）；二次均衡后仍超限即不可行。禁止为过预算拆单元、逐 cue 补译、截字/缩字/改写、移动或删除锚。
7. **显式长度预算失败码**：新增 violation `check = "zh_line_budget_infeasible"`（`level=error`；**码名保留，标“待 Lead 最终确认”**），触发条件为 `_visible(全文) > Σ cap_c`，或任一 `cap_c == 0` 的 cue 必须承载文本，或二次均衡后仍有段超 `cap_c`；payload 至少含 `unit_id`、`total_visible`、`cue_caps`、`deficit`、`blocked_cue_ids`。**兼容策略**：顶层仍抛既有 `TranslationError` → Runner 落 `status=failed/stage=stage1/error.code=translation_failed`，不新增作业状态、API 错误码或重试次数；`zh_line_chars`（行级）保留为折叠后兜底，新码只在“总量/分配不可行”层出现；既有按 `zh_line_chars`/`line_budget` 断言的用例语义不变。该码是**唯一**仍硬失败的翻译校验项，与第 1 条数字软语义互不影响。
8. **单一预算口径来源**：`cap_c` 与可用行数只在 `semantic_units.py` 暴露一个确定性函数（如 `unit_line_budget(unit, cfg)`），`translate_validate.py` 与 `translate.py` 只调用，不得复制 22/1–2 行口径，不得新增第二份常量或配置键；`config.yaml` 键名与数值不动。
9. **重试反馈带字数上限**：`_compress_feedback` 组装提示时追加“本单元中文总字数 ≤ <Σcap_c>（每行 ≤22，行数合计 <N>）”，数值来自第 8 条同一函数；不得改 `pipeline/asr/templates/`，不得改 `translate.compress_max_retries`、失败语义或审计结构。重试诱因只剩 `zh_line_budget_infeasible` 等既有硬项，数字告警不进提示、不驱动重试。
10. 整句语义单元仍整体进出 LLM；Stage1/TTS/Compress/Render 既有 DONE 契约不重开；禁止 per-cue 回退、fuzzy 匹配、拆单元。
11. **可选“严格模式”：默认不实现（可选扩展）**：若将来提供 `translate.strict_numeric_check` 开关（默认关），开启时才把数字告警升级为 `number_sequence` 失败。本卡不实现、不加配置键；理由：Lead 已定“检测但不拦”，严格模式会把本次已定性的冠词样例重新拦死，且无已证实的使用场景。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_number_coverage.py`。
   - 断言（软语义）：源 `['1','1']` 译 `['1','1','一场']` 通过且**无任何异常、无重试**，同时 `warnings.json` 出现且仅出现一条 `type=extra`、`value='1'`、`source_count=2`、`translated_count=3`、`hits=['一']`、`singular_article=true`；缺值记 `missing`、译方同值次数**少于**源记 `count`、译方多余一律记 `extra`（含源方同名次存在的情形），三类可并存且互不吞并；多余非弱数字（多出`三`/`一百`）、无源数字时出现数字均只出告警、单元仍通过；`weak` 标注只用既有量词表（表外量词 `singular_article=false`，告警仍写入）；多余项不产生锚、锚序与 `demoted_anchors` 不变；告警确定性排序、同输入重跑字节一致。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_line_budget.py`。
   - 断言：85 字 / 4 cue（`cap` 合计 88）切分后每段 `_visible ≤ cap_c`、每行 ≤22、切点严格递增、不切 ASCII 专名、锚点位置不移动；`L > Σcap`、`cap_c==0` 需承载、锚钉死致超限三种场景均返回 `zh_line_budget_infeasible` 且携带 `cue_caps/deficit/blocked_cue_ids`；顶层错误码仍为 `translation_failed`，`zh_line_chars` 与 `line_budget` 既有用例不变。
3. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_line_budget.py -k replay`。
   - 断言：以 `resource/jobs/20261130021529-ab9640a6/work/asr/refine/lecture20_30s/translate/failure.json` 的 `diagnostics.raw_output` 三次真实 attempt 文本与 `units[2]`（`unit_0003`）为固定 fixture，离线重放 `validate_semantic_response`：**结论必须是成片成功**（不落 `translation_failed`，至少一次 attempt 全部硬项通过）；三次均**不得**出现 `number_sequence`；`attempt#2` 的 `warnings.json` 必须含 `extra` 且 `value='1'`、`hits` 含 `一`（`一场` 冠词译法）；`attempt#1`、`attempt#3` 切分后每段 `_visible ≤ cap_c` 且每行 ≤22，不存在 `zh_line_chars`/`zh_line_budget_infeasible`；`attempt#2` 若行宽不可行只允许报 `zh_line_budget_infeasible`（不得因数字失败）。fixture 由 verify 复制为测试数据，不得改写 job 目录。
4. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translate_validate.py tests/asr/test_translate_runner.py tests/asr/test_translation_semantic_units.py`，并执行 `server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：重试次数、`translation_failed` 接线、审计字段与阶段落点不变；术语/字面锚、`SEMANTIC_SCHEMA_VERSION`、`contract_fingerprint` 断言通过；全量无失败（skip 不计通过）。

## 禁止事项

- 禁止把数字门改回硬拦：不得对 `missing`/`extra`/`count` 任一情形抛 `TranslationError`、置 `number_sequence` 失败、触发重试或中断单元（可选严格模式除外，且默认关）。
- 禁止吞掉告警不写审计：`warnings.json` 必须落盘且含 unit_id、三类 type、源/译序列、次数与命中片段；不得只打日志、不得只在 UI 提示、不得合并成一条导致无法区分 missing/extra/count。
- 禁止把行宽门删除、把 22 放宽或改为软目标、新增第二份 `22`/可用行数常量或新配置键。
- 禁止改 `pipeline/asr/config.yaml` 键名与数值、`templates/`、`translate.compress_max_retries`、失败码集合（作业/API 层）或既有审计结构（只允许新增 `warnings.json`）。
- 禁止切字/截字/缩字/改写译文、拆单元、逐 cue 补译、移动锚点；禁止扩表弱量词、把 `extra` 静默丢弃；禁止改 `tests/`、环境或 lock；收口证据齐全前不得标 DONE。

## 开放问题

1. ~~数字门硬/软~~ **已决（Lead 2026-11-30）**：检测告警、不阻断，见冻结契约 §1–§3。
2. **`zh_line_budget_infeasible` 的 `check` 名称待 Lead 最终确认**（本文按此落地，避免与 `zh_line_chars`/`line_budget` 混淆；改名只改常量与断言字符串）。
3. ~~二次均衡平移上限~~ **已决**：按“可行即收敛、不可行即失败”实现，不设人为次数/幅度上限。
4. 长度预算失败是否暴露到前端文案，需另开前端卡；本卡不改 `web/`。
