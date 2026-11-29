# T-003 Web API 与任务状态

- **ID**：T-003
- **标题**：Web API 与任务状态
- **状态**：DONE
- **负责 agent**：backend
- **并行组**：G2，与 T-005 并行
- **改动边界**：只写 `server/`；实现 FastAPI 路由、任务 DTO、SSE 与文件服务；不得加载模型，不得写 `pipeline/`、`web/`、`tests/` 或仓库根文件。
- **依赖**：T-004；与 T-005 按冻结契约并行，不等待前端完成。
- **输入**：`docs/DESIGN.md` §3（数据契约）、§7（字段级 API）；`docs/SPEC.md` §5（输入输出）、§8（本机与上传定值）。

## 目标

实现冻结的本机单用户 API：上传、任务查询、取消、音色、SSE 事件与白名单产物下载，统一文件任务状态和错误体。

## 验收项

1. 命令：`python -m pytest -q tests/server/test_jobs_api.py`。
   - 断言：multipart `video` 必填且仅 `.mp4`、`voice_id` 默认 `voice_odette`；上传上限 1 GiB=1073741824 字节，Content-Length 与实际接收字节双重校验，超限 400 `upload_too_large`；先查磁盘，不足 507；成功 202 `{id,status}`。
2. 命令：`python -m pytest -q tests/server/test_job_events_api.py`。
   - 断言：`GET /api/jobs/{id}` 字段及状态/阶段/进度/error/artifacts 完全符合 DESIGN；`GET /api/jobs/{id}/events` 的 SSE data 与查询 payload 相同且 seq 递增。
3. 命令：`python -m pytest -q tests/server/test_artifacts_api.py`。
   - 断言：四类 kind、inline/attachment、Range/206 生效；目录穿越与非白名单路径不可读；400/404/409/507 均为 `{code,message}`（含 400 `upload_too_large`）。
4. 命令：`python -m pytest -q tests/server/test_voices_cancel_api.py`。
   - 断言：音色 payload 含默认 Odette；取消路径为 `POST /api/jobs/{id}/cancel` 并返回 `{status}`，终态冲突为 409。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；backend 禁止新增或修改测试。**

## 禁止事项

- 禁止引入数据库、多 worker、多用户/权限或公网部署设计。
- 禁止在 API 进程导入模型或执行推理。
- 禁止改动已冻结路径、字段、四类产物和默认音色。
- 禁止提供任意文件路径读取或删除产物接口。
