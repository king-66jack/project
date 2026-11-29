# T-018 前端进度呈现与 demo 刷新

- **ID**：T-018
- **标题**：前端进度呈现增强与 demo 命名空间刷新（仅前端）
- **状态**：DONE
- **负责 agent**：frontend
- **改动边界**：只写 `web/`（`web/src/components/JobProgress.tsx` 及预览/下载组件呈现层、`web/src/demo/`）；不改 `server/`、`pipeline/`、`tests/`。
- **依赖**：T-017（P2-F 串行）。完成后解锁 T-020；与 T-014 共同解锁 T-019。
- **输入**：`docs/SPEC.md` §3.1；`docs/DESIGN.md` §8.1–§8.3；`web/src/components/JobProgress.tsx`；`web/src/demo/data.ts`。

## 目标

进度区成为强视觉状态区：六阶段（asr/survey/stage1/tts/compress/render）、状态与阶段轨清晰可视；百分比可仅通过无障碍进度表达，不强制重复可见数字；demo 命名空间样片与只读 job 数据刷新到当前真实产物形态。

## 契约要点

- 进度呈现：保留阶段步进/当前阶段高亮、percent 单调前进、失败（error.code/message）、取消中、已取消、成功各态及阶段轨；各态可区分且文字可读，长错误/窄屏不破坏布局。
- 百分比仅用于进度条宽度与 `progressbar` ARIA 值/文本时即满足验收，不要求额外可见百分比数字；保留 ARIA 最小值/最大值/当前值及可访问文本语义。
- demo 刷新：内置只读 job 与本地样片更新为当前管线产物形态（含 compress 阶段与四类产物）；仍不上传、不启动真实任务、不写生产事件、不复用副作用 client。
- **仅前端呈现层**：功能契约/API/数据流零改动；SSE payload 消费方式不变。

## 验收项（测试由 verify 在 tests/ 补；视觉走 design-review）

1. 命令：`python -m pytest -q tests/web/test_progress_demo.py`。
   - 断言：六阶段、状态与阶段轨完整且各态可区分；percent 单调；进度条宽度反映 percent，`progressbar` ARIA 最小值/最大值/当前值及可访问文本保留并一致；允许无额外可见百分比数字；demo 数据只读、无生产 client 副作用调用；API 契约消费不变。
2. 命令：`cd web && npm run build`。
   - 断言：构建通过；既有契约测试全绿。
3. design-review：对照 DESIGN §8 pass。

## 收口证据（Lead 最终 PASS）

- `server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/`：**13 passed**，覆盖六阶段/状态/阶段轨、percent 单调、`progressbar` ARIA 值/文本一致及允许无额外可见百分比数字、demo 只读与无生产 client 副作用。
- 真实 Chrome 验收 **17/17 PASS**；进度状态、窄屏可读性与 demo 刷新纳入最终验收，未改 API/数据流/功能逻辑。

## 禁止事项

- 禁止写 `web/` 之外路径；禁止改 API/数据流/功能逻辑。
- 禁止 demo 触发真实任务或写生产事件。
- 禁止在本卡做全站视觉改版（归 T-020）。