# T-019 Phase 2 收口验收（含多视图与音频伪影回归）

- **ID**：T-019
- **标题**：Phase 2 收口：全量回归、音色/历史/恢复/接线、多视图/长字幕/demo 视觉与 intra 安全验收
- **状态**：DONE
- **负责 agent**：verify
- **改动边界**：只写 `tests/`；不改任何实现代码。
- **依赖**：T-014、T-018、T-021、T-023、T-024、T-020、T-022。
- **输入**：`docs/SPEC.md` §1、§3.1、§5、§6；`docs/DESIGN.md` §7–§10；`docs/TASKS.md` 当前卡验收摘要；`docs/tasks/T-022-intra-pause-artifact-fix.md`。

## 目标

Phase 2 全部功能与措辞收口：自动化全绿 + 上传音色真实 smoke；钉死两层停顿公式、三视图导航/刷新恢复、长字幕对话区、demo 独立静态站、1440/390 视觉与布局验收及 intra 音频拼接安全。

## 执行环境与阻塞口径

- 本轮按 Lead 最新明确指示采用现有环境临时执行；环境问题本轮不处理，`uv` 移除由 Lead 后续负责（deferred）。
- 全量 pytest 固定使用现有 `server/asr/.venv/Scripts/python.exe`。最终结果为 **637 passed / 30 skipped**；API 组因该环境缺 FastAPI 跳过，30 个 API skip 不计通过，已由下述现有 `server/.venv` unittest 专项补齐后收口。
- API 专项固定使用现有 `server/.venv/Scripts/python.exe -m unittest` 覆盖 `tests/server/` 的 T-013/T-015/T-014 契约。该环境由 uv 创建、无 pip/pytest，但可运行 API unittest；最终指定三模块合计 **20 tests OK**。
- 禁止安装依赖、改 lock、执行 `uv sync`、`uv sync --rebuild` 或重建环境；缺依赖不得擅自补齐，API 跳过/导入失败不得记通过，按原口径明确报告 **Lead-owned 环境阻塞**。

## 验收项

1. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q`。
   - 断言：全量 pytest 无失败，T-016/T-017/T-018/T-021/T-023/T-024/T-020/T-022 各卡新增测试无回退；T-013/T-015/T-014 的 API skip 不计通过，必须由下述 API 专项覆盖。
2. 命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/pipeline/test_pause_clamp.py tests/pipeline/ -k "pause_clamp or intra_pause"`。
   - 断言：**单元间** clamp(源间隙×0.40, 0.30, 1.20)：低于下限取 0.30、区间内取乘积、高于上限取 1.20（含 0.40 比例与逐边界计算）；**单元内（源 cue 边界处）** clamp(源静音×0.40, 0.15, 1.20) 同三类边界值，且不再走 `collapse_long_silences` 一刀压 150ms 旧路径。
   - 断言：`source_gap=0` 不强制 floor/insert；仅真实低能量静音且插入点两侧低能量窗口才插入；无活跃语音中停顿；静音/单元拼接无硬零，并有 5–10ms 交叉淡化或低电平底噪；最终时长不变量不回归。
3. API 命令：`server/.venv/Scripts/python.exe -m unittest tests.server.test_voices_api tests.server.test_jobs_history tests.server.test_runner_voice_wiring`。
   - 断言：覆盖 T-013/T-015/T-014 的 `tests/server/` 契约且 20 项 API 测试 OK；音色默认值全批（.wav/20MiB/3–30s/文本≤500/名称≤40/201）、kind、内置拒删 409 `voice_not_deletable`、非终态任务占用拒删 409 `voice_in_use` 且目录保留；历史列表同构降序；`--prompt-wav` 接线且该接线卡 `pipeline/` 零改动；刷新恢复键 `studyhack.last_job_id` + SSE 全量回放。全量 pytest 中的 API skip 不得视为本项通过。
   前端命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/`。
   - 断言：`tests/web/` 覆盖长字幕 5000 cue 限高/不撑长页面、搜索/高亮/媒体定位、滚动暂停跟随/回当前、键盘与刷新恢复；覆盖 demo 双入口独立构建、相对资源、网络零 API 与真实端无 demo 入口。
4. API 命令：`server/.venv/Scripts/python.exe -m unittest tests.server.test_jobs_history`。
   - 断言：`succeeded/failed/cancelled` 三种终态均删除成功（200 `{id,deleted:true}`），删除后历史列表移除该任务；`queued/running/cancelling` 三态均返回 409 且 `code=="job_not_deletable"`、目录保留；不存在返回 404 且 `code=="job_not_found"`。
   - 断言：成功删除后整个 `resource/jobs/{id}/` 不存在，且 `input/`、`work/`、`output/`、`job.json`、`events.jsonl`、`work/cancel.flag` 及全部中间产物均不存在，不得仅删状态文件或部分产物。
   - 断言/证据：分别构造损坏 `job.json` 与无 `job.json` 的孤儿目录，记录 DELETE/查询/列表的实际状态码、错误体、目录保留或移除情况及磁盘回收风险；无法确认任务身份或状态时不得记为成功，行为偏离契约时须记录 deviation/risk，禁止伪造 200 或删除成功。
   前端命令：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/web/test_history_restore.py -k "delete or deletion"`。
   - 断言：前端删除后历史列表移除，清除恢复键 `studyhack.last_job_id` 并回任务库；与既有浏览器删除验收合并执行。
5. 命令：`cd web && npm run build`。
   - 断言：一次构建同时产出真实 `dist/` 与静态 `dist/demo/`；demo 脚本/样式/样片为相对资源，独立壳不引用生产 client；真实端无 demo 入口。
6. 浏览器验证：真实 Chrome 在 **1440×1000** 与 **390×844** 复核工作台、任务库、任务详情三视图与任务跳转。
   - 断言：创建成功或点击历史任务进入详情；三视图深链接、前进/后退、刷新恢复正确；删除当前详情任务后历史列表移除、清除 `studyhack.last_job_id` 并回任务库；SSE 恢复不回归；单一滚动 owner、媒体优先、紧凑产物、层级去重与响应式导航符合 DESIGN §8.3–§8.4，页面壳无第二个长滚动。
7. 浏览器验证：注入 5000 cue 的长字幕对话区，并在桌面与移动视口复核。
   - 断言：滚动区高度保持 `clamp(240px, 48dvh, 560px)` 且区外页面不被撑长；桌面字幕与媒体双栏常驻，移动端点击 cue 定位后媒体可见；全文搜索、命中/当前 cue 双重高亮、点击定位正确；用户滚动暂停自动跟随、回当前可恢复；区域内 ↑↓/Enter/`/`/Esc 正确；刷新恢复 query/cue/follow。
8. 浏览器验证：静态服务直开 `dist/demo/`，在 **1440×1000** 与 **390×844** 做独立站视觉复核并检查网络。
   - 断言：页面与本地样片可用，布局符合 DESIGN §8.3–§8.4；网络请求零 API；无上传/真实任务/生产事件；真实端无 demo 入口。
9. 真实 smoke：经 API 上传一段合规参考音频创建音色，用该音色由 Runner 跑真实样片全链。
   - 断言：TTS 日志显示 zero-shot clone 且 prompt_wav 指向 resource/voices；成片满足既有最终时间轴/抽帧红线；错误码全程落冻结集 400/404/409/507。

## 收口证据（Lead 最终 PASS）

- 全量：`server/asr/.venv/Scripts/python.exe -m pytest -q` → **637 passed / 30 skipped**。30 个 API skip 不计通过，由现有 `server/.venv/Scripts/python.exe -m unittest tests.server.test_voices_api tests.server.test_jobs_history tests.server.test_runner_voice_wiring` 补齐，指定三模块 **20 tests OK**。
- 回归：FIFO 专项连续 **10 轮 PASS**；`tests/server/test_runner_queue.py` 诊断回归 **4 passed**；`tests/pipeline/` 两层 pause/intra 专项 **16 passed**；`tests/web/` **13 passed**。
- 视觉：真实 Chrome **17/17 PASS**，覆盖三视图、长字幕与独立 demo 的桌面/移动验收。
- 真实链路：上传音色 zero-shot smoke **PASS**，最终时长差 **0.007s**（≤0.04s），抽帧确认烧录字幕可见。
- 诊断保障：`tests/server/test_runner_queue.py` 的 `reject_failed_or_cancelled` 遇失败/取消立即抛错，`wait_until` 将诊断附入异常；`_fifo_snapshot` 记录 job 状态/错误、Runner pending/active/last_error、调用顺序与线程栈，并写 `fifo-diagnostics.json`，超时失败同样携带快照。`tests/server/conftest.py` 的 `tmp_path` 位于 `tests/server/.tmp/pytest/`，失败时打印路径并保留，仅成功时清理。**未延长超时**。
- 本轮仅收口文档；未改业务代码、环境或 lock，未安装依赖、未执行 `uv sync`/`--rebuild`。临时双环境口径保留，`uv` 移除仍由 Lead deferred 处理；**不纳入 T-025**。

## 禁止事项

- 禁止写 `tests/` 之外任何路径；禁止替实现 agent 修代码。
- 禁止改 lock、执行 `uv sync`/`--rebuild` 或重建环境；缺依赖必须明确报告 Lead-owned 环境阻塞，不得擅自安装或假记通过。
- 真实 smoke 禁止 mock 模型/复用旧手工产物替代真实链路。
- 禁止恢复 `collapse_long_silences`、改变两层 clamp 公式或最终时长不变量；禁止用 mock 公式代替真实实现。
