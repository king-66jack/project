# T-017 前端历史列表与刷新恢复

- **ID**：T-017
- **标题**：前端历史任务列表、终态删除与刷新恢复（localStorage + SSE 全量回放）
- **状态**：DONE
- **负责 agent**：frontend
- **改动边界**：只写 `web/`（`web/src/App.tsx`、新增 `web/src/components/JobHistory.tsx`、`web/src/api/client.ts`、`web/src/lib/`）；不改 `server/`、`pipeline/`、`tests/`。
- **依赖**：T-016（P2-F 串行）；T-015（联调）。完成后解锁 T-018。
- **输入**：`docs/DESIGN.md` §7.5（全量回放）、§7.7、§8.1（刷新恢复）；`web/src/App.tsx`；`web/src/api/client.ts`。

## 目标

历史任务可见、可恢复查看、可自删；页面刷新后自动恢复最近任务进度，不用轮询、不造前端假象。

## 契约要点（冻结）

- 历史列表：GET /api/jobs，展示状态/阶段/百分比，id 降序；点击恢复查看（终态展示产物，非终态接 SSE）。
- 删除：仅终态提供删除入口且需确认；非终态禁用或明确提示 409 `job_not_deletable`；删除后刷新列表。
- 刷新恢复：创建任务成功写 localStorage 键 **`studyhack.last_job_id`**（键名冻结，不得改名）；页面加载时该键存在则 GET /api/jobs/{id}，非终态建立 SSE **全量回放**恢复进度；终态或删除后清除键；404 清除并回落上传态。
- 恢复进度必须与服务端权威状态一致（percent 单调、终态真实），不得以前端缓存伪造。

## 验收项（测试由 verify 在 tests/ 补）

1. 命令：`python -m pytest -q tests/web/test_history_restore.py`。
   - 断言：键名恒 `studyhack.last_job_id`；创建写入/终态清除/404 清除；刷新后 GET+SSE 全量回放恢复到服务端一致状态；删除仅终态、非终态提示 `job_not_deletable`。
2. 命令：`cd web && npm run build`。
   - 断言：构建通过；既有契约测试全绿；无轮询替代 SSE。

## 收口证据（Lead 最终 PASS）

- `server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/`：**13 passed**，覆盖历史列表、终态删除、`studyhack.last_job_id` 清除及 GET + SSE 全量回放刷新恢复。
- 真实 Chrome 验收 **17/17 PASS**，覆盖三视图跳转、深链接、前进/后退、刷新与删除后回任务库；恢复状态以服务端为准，未改 API/SSE 契约。

## 禁止事项

- 禁止改 localStorage 键名；禁止写 `web/` 之外路径。
- 禁止改后端 API/SSE 契约；禁止前端伪造进度或终态。
- 禁止在本卡做全站视觉改版（归 T-020）。