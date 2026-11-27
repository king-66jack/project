# T-010 Stage1 语义切分与缩短

- **ID**：T-010
- **标题**：Stage1 语义切分与缩短
- **状态**：TODO
- **负责 agent**：pipeline
- **并行组**：G0，最先执行
- **改动边界**：只写 `pipeline/stage1_segment.py`、Stage0 survey 读取适配及其直接辅助代码；不得改 TTS、Render、`pipeline/config.yaml:38-46` 或 `tests/`。
- **依赖**：无；必须先于 T-008，与其他 `pipeline/` 卡串行派发。
- **输入**：`pipeline/stage1_segment.py`；`pipeline/stage0_survey.py`；`docs/ISSUES.md` I-04～I-07；`docs/SPEC.md` §6（语义质量）。

## 目标

修复 I-04～I-07：合句保留标点，LLM prompt 防吞句，参数读取 Stage0 survey；建立 Stage1 作为语义改写/缩短唯一 owner 的契约。

## 验收项

1. 命令：`python -m pytest -q tests/pipeline/test_stage1_merge.py`。
   - 断言：合句保留句末标点，不发生文本粘连；prompt 明确“保留标点、不吞相邻字幕”，回归样例不得把下一句“好”并入上一句。
2. 命令：`python -m pytest -q tests/pipeline/test_stage1_survey.py`。
   - 断言：Stage1 从 survey 读取语速等实测参数，不使用拍脑袋的 150 字/25 秒、0.6s 或 5 字/秒替代 survey 数据；缺失 survey 明确失败。
3. 命令：`python -m pytest -q tests/pipeline/test_stage1_shorten.py`。
   - 断言：按 survey 语速预算进行改写缩短，保留术语、数字和限定条件，不改变原意；输出可被 Runner 用于超槽后的重合成。
4. 命令：`python -m pytest -q tests/pipeline/test_stage1_owner_contract.py`。
   - 断言：语义改写/缩短仅由 Stage1 提供，TTS 输入文本不被改写；保留可审计决策。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- 禁止让 TTS 改文本、截断音频或超上限拉伸替代缩短。
- 禁止引入音频克隆、新模型服务或数据库。
- 禁止越界修改 TTS、VAD、Render 和其他 pipeline 卡所属段。
