# T-027 完整语义单元翻译与确定性回映射

> 本轮 Lead 批准，bug 优先。状态：DONE（2026-11-29 Lead 最终 PASS，确认“翻译通过了”）；实现→verify→真实 smoke 串行收口，跑模型步骤未并行。

- **ID**：T-027
- **标题**：完整语义单元翻译与确定性回映射
- **负责 agent**：pipeline（实现归 `pipeline/asr/`）；backend 仅做 `server/` 必要接线；正式测试归 verify
- **改动边界**：pipeline 只改 `pipeline/asr/` 内翻译单元构建、schema/prompt、LLM 调用、校验、回映射、审计与必要配置；backend 只改 `server/` 内 Runner 失败/路径接线。禁止改 Stage1、`pipeline/subtitle_to_audio.py`、Compress、Render、`web/`、`tests/`、环境或 lock。
- **依赖**：T-010、T-008、T-026 的 DONE 基线；本交付链首卡。T-027 实现 → verify 正式验收 → 真实新管线 smoke，全部通过后才进入 T-028。
- **输入（4 项）**：`docs/SPEC.md` §6；`docs/DESIGN.md` §5.12；`pipeline/asr/config.yaml` 的 `llm/translate/split`；`pipeline/asr/pipeline/translate.py`。
- **状态**：DONE（2026-11-29 Lead 最终 PASS，确认“翻译通过了”）

## 冻结契约

1. 翻译前从既有词级对齐 token 与源 cue 构建完整语义单元，字段至少为 `unit_id/word_span/source_cue_ids/en_text`。`word_span` 为审计中明确的半开区间；单元按源序连续、互不重叠，token 并集完整覆盖源 token，每个源 cue 只归属一个单元。
2. `en_text` 保留单元全部源文本；数字、术语、限定条件不得在构造时丢失。不得为适配 cue/词数/token 预算切开完整单元。
3. 一个完整单元作为一个 LLM 请求单元进出；响应按 `unit_id` 精确匹配，每单元恰好一个非空 `zh_text`。漏/多/重复 ID、空译文、截断响应均拒绝。
4. 译后使用源 token/cue 边界与确定性锚回映射为有序 cue 中文片段；源 token 与目标片段恰好覆盖一次，映射单调、无重叠、无空隙。禁止 LLM 自报 token 对齐、fuzzy 映射和逐 cue 补译。
5. 数字按语义值/顺序/次数硬校验；术语沿用 glossary `translate/keep` 策略。跨 cue 术语在单元层校验后确定性归属；任何缺失、重复、冲突或未知策略均失败。
6. 调用前检查 `llm.max_prompt_tokens`，调用后检查 `llm.num_predict_translate` 和既有字幕行数/字数/CPS 预算。只允许同一完整单元执行 `translate.compress_max_retries` 内的整体重试。
7. 最终缺译、超预算或不可映射时原子保留单元、源覆盖、原始响应、映射、违规与重试审计；Runner 落 `status=failed/stage=stage1/error.code=translation_failed`，不进入 TTS，不发布部分成功的双语 SRT。
8. 旧 cue 粒度缓存不得静默视为 T-027 有效结果；须重新校验或迁移。Stage1 唯一改写 owner、TTS 文本不改、Compress/Render 时间轴与质量门均不变。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_semantic_units.py tests/asr/test_translate_runner.py tests/asr/test_translate_validate.py`。
   - 断言：单元四字段齐全；单元/token/cue 覆盖不重不漏；跨 cue 句子整体入 LLM；响应 ID 精确匹配；回映射完整且确定；数字/术语硬门拒绝缺失、重复、冲突；无逐 cue 补救调用。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_semantic_units.py -k "long_sentence or budget or missing or unmappable or retry"`。
   - 断言：长句保持完整；输入/输出超限、缺译、不可映射均受控失败；重试只重发同一完整单元且次数不超配置；失败不写空串成功缓存、不输出英文-only、不产生部分双语 SRT。
3. 命令：`server/.venv/Scripts/python.exe -m pytest -q tests/server/test_runner_translation_failure.py tests/server/test_runner_pipeline_order.py`。
   - 断言：翻译失败落 `stage1/translation_failed`，审计路径可追溯，TTS/Compress/Render 未执行；成功路径阶段序不变。
4. 命令：`STUDYHACK_RUN_REAL_SMOKE=1 server/asr/.venv/Scripts/python.exe -m pytest -q -s tests/e2e/test_runner_real_smoke.py`。
   - 断言：使用新 Runner、真实模型和新作业产物；smoke30 第 6–8 条跨 cue 语义单元不吞句、不错位，黄金断言或人工核对记录入证据；完整单元审计、数字/术语门与双语 SRT 通过；Stage1/TTS/Compress/Render 无回归。
5. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：全量无失败，skip 不计通过；T-027 新测试与既有翻译/字幕/TTS/压缩/Render 回归均通过。

## 收口证据（2026-11-29）

- **Lead 确认**：最终 PASS，原话“翻译通过了”；T-027 改 DONE，T-028/T-029 保持 TODO。
- **全量验收**：**830 passed / 30 skipped（skip 不计通过）/ 6 subtests passed**；上述验收项已收口。
- **真实新链路**：run `tests/.real_t007/20261129T102359-522fd82f`，job `20261129182400-13569d2e`；使用新 Runner、真实模型和新作业产物，未复用旧手工产物。
- **翻译核对**：smoke30 第 **6–8 条完整语义正确、数字正确、YouTube 归属正确**。
- **全链产物**：**六阶段、四产物齐全**；Stage1/TTS/Compress/Render 无回归。
- **本次收口边界**：只改 `docs/`，未改业务代码、环境或 lock，未提交 git。

## 禁止事项

- 禁止逐 cue 补译、拆完整单元过预算、空串缓存后继续、英文-only 成功、硬截断或 fuzzy 回映射。
- 禁止让 LLM 自报 token 对齐，或放宽数字/术语/预算硬门。
- 禁止重开 Stage1/TTS/Compress/Render，禁止改 `web/`、环境、lock 或现有 venv。
- 禁止由 pipeline 写 `tests/`；收口证据齐全前不得标 DONE。
