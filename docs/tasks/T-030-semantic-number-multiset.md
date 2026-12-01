# T-030 语义单元数字多重集与字面锚顺序门

> 2026-11-30 Lead 批准。状态：TODO；按 T-030 → T-031 串行，T-032 并行。

- **ID**：T-030
- **标题**：语义单元数字多重集与字面锚顺序门
- **负责 agent**：pipeline（实现）；正式测试归 verify
- **改动边界**：只改 `pipeline/asr/pipeline/semantic_units.py` 单文件内的数字门、锚匹配/合并顺序判定及必要审计字段；不得改 `pipeline/asr/config.yaml` 阈值、`translate.py` 调用结构、Stage1、`pipeline/subtitle_to_audio.py`、Compress、Render、`server/`、`web/`、`tests/`、环境或 lock。
- **依赖**：T-027 DONE 基线（完整语义单元、确定性回映射、数字/术语硬门、有限重试）。本卡先于 T-031。
- **输入（4 项）**：`docs/SPEC.md` §5/§6；`docs/DESIGN.md` §5.12（含 2026-11-30 增补）；`pipeline/asr/pipeline/semantic_units.py`（`numeric_occurrences`/`_match_number_occurrences`/`validate_numbers`/`_literal_source_anchors`/`map_unit_to_cues`/`contract_fingerprint`）；`pipeline/asr/config.yaml` 的 `translate` 段。
- **状态**：TODO

## 冻结契约

1. 数字硬门改为**多重集匹配**：单元源数字与译文数字按规范化值比较 `(value, count)` 集合相等；**彻底放弃出现顺序核对**，删除/停用原 `number_sequence` 顺序违规语义。缺值、多值、同值次数不符仍必须失败。
2. 顺序正确性由**术语锚**、**字面（ascii 大写专有名词）锚**的源序约束与**源 cue/token 边界投影**保证；术语硬门（`translate/keep` 的译名/保留英文与次数）与字面锚次数、源序校验保持不变。
3. 数字位置锚仅作确定性提示：同 `value` 的第 k 次源出现对第 k 次目标出现；数字锚**不得单独**触发“目标锚点顺序与源序冲突”或“锚点重叠”失败。数字锚与术语/字面锚冲突时，以术语/字面锚与边界投影为准，仍须确定性、可审计。
4. 术语/字面锚之间的源序冲突、重叠、无法唯一映射仍按 T-027 受控失败；禁止 per-cue 回退、fuzzy 匹配、拆单元、放宽值与次数或把违规降级为 warning。
5. 整句语义单元仍整体进出 LLM；`translate.compress_max_retries` 内整体重试次数与失败码（`translation_failed`）、审计结构不变。
6. **不 bump `SEMANTIC_SCHEMA_VERSION`**；`numeric_occurrences` 不计入 `contract_fingerprint` 的现状保留，既有 fingerprint 对同输入保持一致。
7. Stage1/TTS/Compress/Render 既有契约不重开；数字/术语硬门保留，重试次数与语义不变。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_number_multiset.py`。
   - 断言：源 `[1,2]` 译文顺序 `[2,1]` 通过（多重集相等）；缺值、多值、`1` 出现 2 次而译文 1 次均失败；同值多次按 k 对 k 分配且映射单调；数字锚单独乱序不判失败。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translation_semantic_units.py -k "term or literal or anchor or mapping"`。
   - 断言：术语 `translate/keep` 译名/英文与次数硬门不变；字面锚与数字锚作为**一个提示锚整组**处理——整组源序单调且不与已有锚重叠才接入，否则整组降级进 `demoted_anchors`（可审计），回退到术语锚与源 cue/token 边界投影（经 `_adjust_cut` 收敛，严格递增、不切 ASCII 专名）；仅“字面锚 vs 术语锚”硬冲突仍失败；值/次数不符的失败码沿用 `number_sequence`；无 per-cue 补救调用；提示锚降级后长换序单元可能切在短语中间，属已知限制（不违约）。
3. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/asr/test_translate_validate.py tests/asr/test_translate_runner.py`。
   - 断言：重试次数、`translation_failed` 失败接线、审计字段不变；`test_runner` 侧阶段序与失败落点不变。
4. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：全量无失败（skip 不计通过）；`SEMANTIC_SCHEMA_VERSION` 与 `contract_fingerprint` 断言通过；既有翻译/字幕/TTS/压缩/Render 回归通过。

## 禁止事项

- 禁止恢复数字顺序核对、把多重集放宽为“包含即可”、或忽略次数。
- 禁止让数字锚单独判乱序/重叠失败，禁止 per-cue 补译、fuzzy 匹配、拆单元或降级 warning。
- 禁止 bump `SEMANTIC_SCHEMA_VERSION`、改 `contract_fingerprint` 参与字段、改术语策略或配置阈值。
- 禁止改 `tests/`、环境、lock 或其他生产文件；收口证据齐全前不得标 DONE。
