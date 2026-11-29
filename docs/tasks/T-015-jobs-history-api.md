# T-015 历史任务 API（列表/终态删除）

- **ID**：T-015
- **标题**：历史任务 API：GET /api/jobs 列表、DELETE /api/jobs/{id} 仅终态
- **状态**：DONE
- **负责 agent**：backend
- **改动边界**：只写 `server/`（`server/api/jobs.py`、`server/runner/store.py` 列表/删除协同）；不改 `pipeline/`、`web/`、`tests/`。
- **依赖**：无；与 T-013 逻辑并行（共享文件由调度串行派发）；完成后解锁 T-014。
- **输入**：`docs/DESIGN.md` §7.7、§3；`docs/SPEC.md` §5；`server/api/jobs.py`；`server/runner/store.py`。

## 目标

提供历史任务列表与用户自删入口：列表与单任务 payload 同构、id 降序；删除仅终态，非终态一律拒删，落实"产物永久保留至用户自删"。

## 契约要点（DESIGN §7.7 冻结）

- `GET /api/jobs` → 200 `{jobs:[...]}`，元素与 §7.2 同构，id 降序（最新在前），空时为空数组；来源为目录扫描 + 内存队列状态，不引数据库。
- `DELETE /api/jobs/{id}`：仅 `succeeded/failed/cancelled` 可删，200 `{id,deleted:true}`，移除整个 `resource/jobs/{id}/` 并同步内存状态。
- **`queued/running/cancelling` 均拒删 409 `job_not_deletable`**（Lead 批准冻结码）；不存在 404。
- 不得级联删除其他任务或音色；取消语义（cancel.flag + 进程树终止）不变。

## 验收项（测试由 verify 在 tests/ 补，依赖本卡完成）

1. 命令：`python -m pytest -q tests/server/test_jobs_history.py`。
   - 断言：列表含全部任务、元素与 GET /api/jobs/{id} 同构、id 降序、空目录返回空数组。
2. 命令：`python -m pytest -q tests/server/test_jobs_history.py -k delete`。
   - 断言：三种终态删除 200 且目录移除、内存状态同步；queued/running/cancelling 三态均 409 且 code==`job_not_deletable`、目录保留；不存在 404；删除不影响其他任务。

## 收口证据（Lead 最终 PASS）

- `server/.venv/Scripts/python.exe -m unittest tests.server.test_voices_api tests.server.test_jobs_history tests.server.test_runner_voice_wiring`：指定三模块合计 **20 tests OK**，覆盖本卡列表同构降序、三种终态整目录删除、`queued/running/cancelling` 三态 409 `job_not_deletable` 且目录保留、不存在 404。
- 全量 `server/asr/.venv/Scripts/python.exe -m pytest -q` 为 **637 passed / 30 skipped**；30 个 API skip 不计通过，由上述现有 `server/.venv` unittest 专项补齐。本轮临时双环境口径保留，`uv` 移除仍 deferred。

## 禁止事项

- 禁止删除非终态任务或提供强制删除参数；禁止引入数据库。
- 禁止改动 SSE payload、创建/取消/产物下载等冻结契约。
- 禁止写 `pipeline/`、`web/`、`tests/`。