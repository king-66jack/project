# T-044 TTS 首装 pip 构建确定性修复与失败文案

> 2026-12-02 Lead 批准（紧急小卡，backend 已并行实现中）。状态：**DONE**（2026-12-02 回填；自动验收 9 passed，干净 venv 真实构建与打包产物核对仍为人工待办，见“验收记录”）；排在派单最前，已解除首装阻塞。

- **ID**：T-044
- **标题**：所有 pip install 注入 `--constraint`（`setuptools<81`），修复 `openai-whisper==20231117` 隔离构建崩溃；stderr tail 截断保留包名；③ 失败文案改为“需修复安装环境/安装包”
- **负责 agent**：backend（`server/runtime_bootstrap.py`、新增 `server/runtime_constraints.txt`）+ frontend（`web/desktop/setup/index.html:151,212` 文案）；正式测试归 verify
- **改动边界**：只写 `server/runtime_bootstrap.py`（`_pip` 注入 constraint、`_tail` 截断策略）、新增 `server/runtime_constraints.txt`、`web/desktop/setup/index.html` 两处文案。不得改 requirements 版本、`pipeline/`、`server/runner/*`、`server/api/*`、其它 setup 文件、`tests/`。
- **依赖**：无（独立 bug 卡）；T-035/T-036 引导器基线。
- **输入（4 项）**：`server/runtime_bootstrap.py:693-700`（`_pip` 唯一 pip 入口）、`:781-800`（重试与 `pip_failed.tail`）、`:829-831`（`_tail` limit=400）、`web/desktop/setup/index.html:151,212`。
- **状态**：DONE（自动验收通过；人工两项未执行）

## 断点（现状证据）

1. `runtime_bootstrap.py:694` 命令为 `python -m pip install --disable-pip-version-check <args>`，无 constraint；`openai-whisper==20231117` 是 sdist，隔离构建新拉 `setuptools>=81`（已移除 `pkg_resources`），导入即崩，pip 报 `Preparing metadata (setup.py) ... error`。
2. `_tail(limit=400)` 只保留末 400 字符，pip 的“哪个包、哪个构建后端”信息常在更早位置，被截掉后 ③ 只剩无意义末行。
3. `setup/index.html:151` 承诺“中途失败可重试”，`:212` 重试区无“需修复环境/安装包”的定性，误导用户反复点击。

## 冻结契约

1. **约束文件**：新增 `server/runtime_constraints.txt`，内容仅一行 `setuptools<81`（末尾 LF）；随 `server/` 源码进入安装包（`electron-builder.yml` 的 `from: ../server` 已覆盖，不得被过滤规则排除）。
2. **注入点唯一**：`_pip()` 构造命令固定为 `python -m pip install --disable-pip-version-check --constraint <server_dir>/runtime_constraints.txt <args>`；路径由 `Path(__file__).resolve().parent / "runtime_constraints.txt"` 求得，不依赖 cwd。
3. **缺失即失败**：constraint 文件不存在 → `BootstrapError(code="runtime_constraint_missing", message=<绝对路径>)`；禁止“无 constraint 继续装”或远程兜底。
4. **截断修复**：`_tail` 不得丢包名与错误主因。实现取“头部 1200 + 尾部 2800”（总 ≤4000，超出时中间省略标记 `…`），或等价策略；保证 `pip_failed.tail` 与最终 `BootstrapError.message` 都能看到 `openai-whisper==20231117`、`Preparing metadata`、`ModuleNotFoundError: No module named 'pkg_resources'` 中至少包名与错误类型。
5. **其余不变**：镜像 URL、`--prefer-binary`、重试次数、超时、venv 创建、模型下载、日志落点、`_pip` 调用方签名均不改；不加 `--no-build-isolation`、不在 venv 外预装 setuptools、不改 requirements pin。
6. **前端文案**：`:151` ③ lede 与 `:212` 重试区改为“该步骤需要修复安装环境/安装包后才能继续”；保留“重试安装”按钮（修复后可用），不承诺自动重试成功、不隐藏失败原因。

## 涉及文件（写边界）

1. `server/runtime_constraints.txt`（新增，一行）。
2. `server/runtime_bootstrap.py`：`_pip` 加 `--constraint`；`_tail` 改头尾保留；`BootstrapError` 新错误码；`pip_failed` 日志结构不变（仍含 `tail`）。
3. `web/desktop/setup/index.html`：`151` 与 `212` 两处文案（`:212` 含 `install-error-recovery` 或重试区说明，具体行以实现时文件为准，其余文案不动）。
4. **允许新增测试**（归 verify 落 `tests/`）：`tests/server/test_t044_pip_constraint.py`。

## 实现要点

1. `_pip` 内拼接顺序固定：`--constraint` 必须在 `*args` 之前，便于断言与 pip 解析一致。
2. `_tail` 保留函数签名 `_tail(text, limit=400)` 的调用兼容；内部改为“`limit` 为总预算”或新增 `head` 参数时保持默认调用处零改动。
3. 约束文件用 UTF-8 无 BOM、LF；不得写多行注释（避免 pip 解析噪音）。
4. 文案改动控制在两处；不改 ③ 其它按钮/流程，不与 T-041 品牌替换冲突（先本卡后 T-041）。

## 验收（verify 落地；未执行不得计 PASS）

1. `server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t044_pip_constraint.py`
   - 用 fake python 捕获 argv：`_pip(python, ["openai-whisper==20231117"], step)` 的命令同时含 `--disable-pip-version-check`、`--constraint <repo>/server/runtime_constraints.txt`，顺序在包名之前；文件内容严格为 `setuptools<81`。
   - 删除/改名 constraint 文件 → `BootstrapError.code=="runtime_constraint_missing"` 且消息含绝对路径；不得回退无 constraint。
   - `_tail`：构造 10k 字符 stderr，包名与 `Preparing metadata` 位于第 5000 字符附近 → 返回文本同时包含包名与错误类型，长度 ≤4000；重试耗尽后的 `BootstrapError.message` 同样包含。
   - 断言镜像/重试/超时参数与基线一致（零改动）。
2. **真实复现（人工/半自动，Lead 执行）**：干净 venv 执行 `python -m venv t && t\Scripts\python -m pip install --constraint server/runtime_constraints.txt openai-whisper==20231117`（可 `--no-deps` 加速），断言构建成功、venv 内 `import pkg_resources` 可用（setuptools<81）；失败时日志含包名。未执行不得计 PASS。
3. **打包**：`npm --prefix web run desktop:build` 后断言 `resources\server\runtime_constraints.txt` 存在且内容一致；`pip_failed` 日志字段未变。
4. **文案**：静态断言 `web/desktop/setup/index.html` 含“该步骤需要修复安装环境/安装包后才能继续”，且原“中途失败可重试”不再作为无条件承诺出现。

## 禁止事项

- 禁止无 constraint 安装、禁止远程/动态拉 constraint、禁止把 `setuptools<81` 写进每个 requirements 文件制造多份真源。
- 禁止 `--no-build-isolation`、禁止预装 setuptools 到内置 Python、禁止改 requirements pin/镜像/重试/超时。
- 禁止继续用 400 字符 tail；禁止吞掉 stderr；禁止把失败改写为成功或标 warning。
- 禁止改 pipeline/runner/api、其它 setup 文案、品牌（T-041）、测试落盘；禁止编造安装成功证据。

## 开放问题

1. **约束范围**：默认只锁 `setuptools<81`；若后续其它包出现同类构建后端问题，另立卡扩展 constraint，本卡不预先加行。
2. **失败文案的后续动作**：本卡只改文案不做自动修复；是否需要“打开日志/复制诊断”按钮由 Lead 另定。

## 验收记录（architect 回填，2026-12-02）

**结论**：DONE（自动部分）；人工两项未执行、未计 PASS。

1. **自动验收（通过）**
   - 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t044_pip_constraint.py`
   - 结果：**9 passed**。
   - 覆盖事实：`_pip` 构造的命令同时含 `--disable-pip-version-check` 与 `--constraint <server_dir>/runtime_constraints.txt` 且位于包名之前；`server/runtime_constraints.txt` 内容为 `setuptools<81`；constraint 文件缺失时抛 `BootstrapError(code="runtime_constraint_missing")` 且消息含绝对路径、不回退无 constraint；`_tail` 改为头 1200 + 尾 2800 并回插命中关键行，10k stderr 下仍同时保留包名与 `Preparing metadata`、长度 ≤4000；镜像/重试/超时参数与基线一致。
2. **实现落点（事实）**
   - `server/runtime_bootstrap.py`：`_pip` 注入 constraint；`_tail` 头尾保留；新增 `runtime_constraint_missing` 错误码。
   - `server/runtime_constraints.txt`：新增，一行 `setuptools<81`。
   - `web/desktop/setup/index.html`：③ lede 与重试区文案改为“该步骤需要修复安装环境/安装包后才能继续”。
3. **人工待办（未执行，不得计 PASS）**
   - 验收 2：干净 venv 真实复现（`python -m venv t && t\Scripts\python -m pip install --constraint server/runtime_constraints.txt openai-whisper==20231117`，断言 `import pkg_resources` 可用）。
   - 验收 3：`npm --prefix web run desktop:build` 后断言 `resources\server\runtime_constraints.txt` 存在且内容一致。
