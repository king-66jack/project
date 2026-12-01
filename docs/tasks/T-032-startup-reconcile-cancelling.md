# T-032 启动 reconcile 与孤儿 cancelling 删除

> 2026-11-30 Lead 批准。状态：TODO；与 T-030/T-031 并行（仅 `server/`）。

- **ID**：T-032
- **标题**：启动 reconcile 与孤儿 cancelling 删除
- **负责 agent**：backend（实现）；正式测试归 verify
- **改动边界**：只改 `server/runner/runner.py` 单文件（`Runner.start` 前 reconcile、活跃判定、`delete` 的 cancelling 例外）；可只读复用 `server/runner/process.py` 的 `pid_alive` 等既有工具，不改其语义。不得改 `server/api/`、`server/app.py`、`store.py`、状态枚举、`pipeline/`、`web/`、`tests/`、环境或 lock。
- **依赖**：T-003/T-004/T-015 DONE 基线（取消、Runner 删除、状态机、作业目录契约）。与 T-030/T-031 无写冲突，可并行。
- **输入（4 项）**：`docs/SPEC.md` §5/§8（2026-11-30 增补）；`docs/DESIGN.md` §7.3/§7.7/§9（增补）；`server/runner/runner.py`（`start`/`cancel`/`delete`/`_run_job`）；`server/runner/process.py` 与 `server/runner/models.py`（只读参考）。
- **状态**：TODO

## 冻结契约

1. 状态枚举保持冻结 6 值 `queued/running/cancelling/succeeded/failed/cancelled`，**不新增 `interrupted`**。
2. 启动 reconcile 在 Runner 线程接受任务之前执行：扫描 `resource/jobs/` 中 `status=cancelling` 的任务，逐个判定是否仍有活动执行者；`queued/running` 孤儿不在本卡自动改写范围（仍 409，需另行批准）。
3. 活跃判定**不得只看 PID**：必须同时满足（a）PID 存在；（b）该 PID 的命令行包含该任务/runner 标记（任务 ID、作业目录片段或 runner 标记）；（c）进程启动时间晚于任务创建且早于当前，属合理区间。任一不满足（含 PID 被无关进程复用）即判**不活跃**。
4. 真活跃：保持 `cancelling`、不杀进程、不重发取消、不删除；`DELETE /api/jobs/{id}` 继续 409 `job_not_deletable`。
5. 不活跃：将该任务落 `cancelled` 并追加一条 `events.jsonl` 终态事件（`seq`/`ts`/`payload` 与查询同构）；`error` 置 null 或保留既有取消错误，`percent` 不倒退。
6. reconcile **只写 `job.json` 与 `events.jsonl`**：不删除/移动作业目录、不动 `input/`/`work/`/`output/` 产物、不重跑任务、不清理中间文件。
7. 删除规则：`cancelling` 仅在按第 3 条确认无活动 runner/子进程后放行删除（先落 `cancelled` 再按终态删除，成功 200）；判定真活跃仍 409；`queued/running` 无论活跃与否一律 409。删除仍不得级联其他任务或音色。
8. 进程查询失败或 `job.json` 不可读时保守处理：视为“可能活跃”，保持原状态并告警，不落 `cancelled`、不杀进程；reconcile 异常须可见，不得静默导致永久 `cancelling`。
9. 取消流程本身（写 `cancel.flag`、`taskkill /T /F` 进程树）与 `cancel` API 语义不变；关联 ISSUES 2026-11-30 死机记录，不改历史行。

## 验收项（verify 在 `tests/` 落地）

> server 测试需 fastapi 依赖：用 `server/asr/.venv/Scripts/python.exe` 并把 `PYTHONPATH` 桥接到 `D:\you-can-do-it\server;D:\you-can-do-it\server\.venv\Lib\site-packages`。

1. 命令：`PYTHONPATH="D:\you-can-do-it\server;D:\you-can-do-it\server\.venv\Lib\site-packages" server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_startup_reconcile.py`。
   - 断言：`cancelling` 任务在启动 reconcile 后，真活跃（PID 存在 + 命令行含任务/runner 标记 + 启动时间合理）保持 `cancelling` 且删除 409、进程未被杀；PID 复用/命令行不含标记/启动时间不合理判不活跃并落 `cancelled`；`queued/running` 不被改写。
2. 命令：`PYTHONPATH="D:\you-can-do-it\server;D:\you-can-do-it\server\.venv\Lib\site-packages" server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_jobs_delete_cancelling.py`。
   - 断言：确认无活动的 `cancelling` 删除返回 200 并移除整个作业目录；真活跃仍 409 `job_not_deletable`；`queued/running` 仍 409；`job.json` 不可读时拒删且不改写。
3. 命令：`PYTHONPATH="D:\you-can-do-it\server;D:\you-can-do-it\server\.venv\Lib\site-packages" server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_startup_reconcile.py -k "io or audit or only_state"`。
   - 断言：reconcile 仅改 `job.json` 与 `events.jsonl`；`input/`/`work/`/`output/` 树与产物字节哈希不变；`events.jsonl` 追加终态且 payload 与 `GET /api/jobs/{id}` 同构；状态枚举仍 6 值。
4. 命令：`PYTHONPATH="D:\you-can-do-it\server;D:\you-can-do-it\server\.venv\Lib\site-packages" server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/`，并执行 `server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：server 取消/删除/Runner 既有回归无失败，全量无失败（skip 不计通过）。

## 禁止事项

- 禁止新增 `interrupted` 或改动 6 值状态枚举、`Stage` 枚举或 `job.json`/事件面冻结字段语义。
- 禁止只凭 PID 存在判活跃，禁止在真活跃时杀进程或发新取消；禁止把 `queued/running` 自动改写或放行删除。
- 禁止 reconcile 删除/移动目录、清理产物或重跑任务；禁止改 `server/api/`、`app.py`、`store.py` 以外的实现落点。
- 禁止改 `tests/`、环境或 lock；收口证据齐全前不得标 DONE。
