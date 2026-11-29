# T-009 参数收口与 Ollama 生命周期

- **ID**：T-009
- **标题**：参数收口与 Ollama 生命周期
- **状态**：DONE
- **负责 agent**：pipeline
- **并行组**：G0，与 T-006 并行；与其他 pipeline 卡实际串行派发
- **改动边界**：只写 `pipeline/asr/config.yaml`、Ollama 调用/仲裁所属代码及非专项硬编码参数段；`pipeline/config.yaml:38-46` 顶层 `stage4_render` 烧录配置归 T-011，不得修改；VAD、Stage1、TTS、Render 专项段分别归 T-008/T-010/T-011，不得越界，不得写 `tests/`。
- **依赖**：无；不得与 T-010/T-008/T-011 同时写 `pipeline/`。
- **输入**：`docs/DESIGN.md` §3（配置）、§4（模型生命周期）；`docs/ISSUES.md` I-09/I-10；`pipeline/asr/pipeline/arbitrate.py`。

## 目标

修复所属范围数值参数硬编码，确保 Ollama 正常、异常及 legacy 调用均使用 `keep_alive=0`，配合 Runner 的串行资源边界。

## 验收项

1. 命令：`python -m pytest -q tests/asr/test_arbitrate_runner.py tests/pipeline/test_ollama_lifecycle.py`。
   - 断言：所有所属 Ollama 请求显式传 `keep_alive=0`，包括异常与 legacy 分支，不只依赖默认保温过期。
2. 命令：`python -m pytest -q tests/pipeline/test_config_values.py`。
   - 断言：所属范围可调数值从 `pipeline/asr/config.yaml` 读取，无重复硬编码阈值；专项卡边界未被改动。
3. 命令：`git diff -- pipeline/asr/config.yaml pipeline/config.yaml`。
   - 断言：本卡不得修改 `pipeline/config.yaml:38-46`；该段仅由 T-011 修改。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；pipeline 禁止写 `tests/`。**

## 禁止事项

- **禁止修改 `pipeline/config.yaml:38-46`**。
- 禁止实现 Runner/API/安装脚本，禁止改动 VAD/TTS 模型卸载和 Stage1 语义逻辑。
- 禁止引入模型并行或常驻 API 模型。
- 禁止借参数收口改变冻结质量阈值。
