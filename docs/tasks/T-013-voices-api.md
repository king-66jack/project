# T-013 音色管理 API（上传/列表 kind/删除）

- **ID**：T-013
- **标题**：音色管理 API：POST /api/voices、GET 增 kind、DELETE /api/voices/{id}
- **状态**：DONE
- **负责 agent**：backend
- **改动边界**：只写 `server/`（`server/api/voices.py`、`server/api/storage.py` 或新增音色存储模块、`server/app.py` 路由挂载）；运行时数据落 `resource/voices/{id}/`（API 生成，同 Runner 生成 resource/jobs 先例）。不改 `pipeline/`、`web/`、`tests/`。
- **依赖**：无；与 T-015 逻辑并行（改动文件不重叠，共享文件由调度串行派发）；完成后解锁 T-014。
- **输入**：`docs/DESIGN.md` §7.4、§3（voice.json 契约）；`docs/SPEC.md` §5；`server/api/voices.py`；`server/api/storage.py`。

## 目标

按 Lead 批准默认值全批实现用户上传参考音频零样本音色的服务端管理：上传校验、`resource/voices/` 存储、列表合并内置与上传音色（`kind` 字段）、仅上传音色可删。

## 契约要点（DESIGN §7.4 冻结）

- POST：multipart；`audio` 仅 `.wav`、≤20 MiB = 20971520 字节、时长 3–30s；`text` ≤500 字必填；`name` ≤40 字必填。成功 201 `{id,name,default:false,kind:"uploaded"}`；不合规 400；磁盘预检不足 507；名称/id 冲突 409。
- 落盘 `resource/voices/{id}/{prompt.wav,prompt.lab,voice.json}`，原子落盘；`voice.json` 见 DESIGN §3。
- GET：每项 `{id,name,default,kind}`，kind 仅 `builtin|uploaded`；合并 `server/tts/voice_*` 与 `resource/voices/`；默认恒 `voice_odette`。
- DELETE：仅 uploaded 可删，200 `{id,deleted:true}` 并移除目录，不得级联删除任务；被 `queued/running/cancelling` 任务引用的上传音色拒删 **409 `voice_in_use`** 且目录保留（实现证据 `server/api/voices.py:332-339`，占用状态判定见 `:350-363`）；内置 409 `voice_not_deletable`；不存在 404；其余删除约束不变。
- 错误体统一 `{code,message}`，状态码落冻结集 400/404/409/507；API 不加载模型（时长校验用轻量 WAV 解析，不引入推理依赖）。

## 验收项（测试由 verify 在 tests/ 补，依赖本卡完成）

1. 命令：`python -m pytest -q tests/server/test_voices_api.py`。
   - 断言：合法上传 201 且三文件落盘、voice.json 字段齐全；非 .wav / >20MiB / 时长 <3s 或 >30s / 文本 >500 / 名称 >40 / 缺字段均 400；磁盘不足 507；重名 409。
2. 命令：`python -m pytest -q tests/server/test_voices_api.py -k "list or delete"`。
   - 断言：GET 含 kind 且默认项恒 voice_odette；DELETE uploaded 200 目录移除；`queued/running/cancelling` 任一任务引用该音色时 DELETE 均 409 `voice_in_use` 且音色目录保留、不得级联删任务；DELETE 内置 409 `voice_not_deletable`；不存在 404；错误体恒 `{code,message}`。

## 收口证据（Lead 最终 PASS）

- `server/.venv/Scripts/python.exe -m unittest tests.server.test_voices_api tests.server.test_jobs_history tests.server.test_runner_voice_wiring`：指定三模块合计 **20 tests OK**，覆盖本卡上传校验、`kind` 列表、仅上传可删、内置 409 `voice_not_deletable`、非终态占用 409 `voice_in_use` 且目录保留。
- 全量 `server/asr/.venv/Scripts/python.exe -m pytest -q` 为 **637 passed / 30 skipped**；30 个 API skip 不计通过，由上述现有 `server/.venv` unittest 专项补齐。本轮临时双环境口径保留，`uv` 移除仍 deferred。

## 禁止事项

- 禁止写 `pipeline/`（含 `subtitle_to_audio.py`、config）、`web/`、`tests/`。
- 禁止 API 进程加载任何推理模型；禁止引入数据库。
- 禁止改动 GET /api/jobs、SSE payload 等既有冻结契约；禁止删除内置音色资产。