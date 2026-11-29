# T-016 前端音色管理

- **ID**：T-016
- **标题**：前端音色管理：上传/列表（kind）/删除交互
- **状态**：DONE
- **负责 agent**：frontend
- **改动边界**：只写 `web/`（`web/src/components/VoiceSelect.tsx` 扩展或新增 VoiceManager、`web/src/api/client.ts`、`web/src/contract.ts`）；不改 `server/`、`pipeline/`、`tests/`。
- **依赖**：T-013（联调）；按冻结 API 契约可先行开发（T-005 先例）。P2-F 串行首卡，完成后解锁 T-017。
- **输入**：`docs/DESIGN.md` §7.4、§8.1；`web/src/components/VoiceSelect.tsx`；`web/src/api/client.ts`。

## 目标

音色区支持用户上传参考音频、区分内置/上传（kind 徽标）、删除上传音色；默认 Odette 不变。

## 契约要点（DESIGN §7.4/§8.1 冻结）

- 上传表单：仅 `.wav`、≤20 MiB、参考文本 ≤500 字、名称 ≤40 字，前端预校验超限不发请求；时长 3–30s 以服务端校验为准（400 错误可读展示）。
- 列表渲染 `kind: builtin|uploaded`；删除仅限 uploaded 且需确认；内置不可删（无删除入口或明确禁用）；409/400/507 错误体 `{code,message}` 可读呈现。
- 上传成功后刷新列表并可选中新音色；api/demo 命名空间隔离不变，demo 不得触发真实上传/删除。

## 验收项（测试由 verify 在 tests/ 补；视觉走 design-review）

1. 命令：`python -m pytest -q tests/web/test_voice_manager.py`。
   - 断言：预校验超限不发请求；kind 正确渲染；删除仅 uploaded 且有确认；错误态可读；demo 命名空间无副作用调用。
2. 命令：`cd web && npm run build`。
   - 断言：类型与构建通过；既有功能契约测试全绿（API/数据流不变）。
3. design-review：对照 DESIGN §8 组件/状态完整性 pass。

## 收口证据（Lead 最终 PASS）

- `server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/`：**13 passed**，覆盖音色上传预校验、`kind` 呈现、仅上传音色删除及确认、错误态与 demo 无副作用。
- 真实 Chrome 验收 **17/17 PASS**，覆盖工作台等真实端视图与交互；最终 PASS 纳入本卡契约，未改 API/数据流。

## 禁止事项

- 禁止写 `web/` 之外任何路径；禁止改动 API 契约/数据流。
- 禁止 demo 复用会触发副作用的生产 client。
- 禁止在本卡做全站视觉改版（归 T-020）。