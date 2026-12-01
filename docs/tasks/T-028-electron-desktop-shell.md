# T-028 Electron 桌面壳与每用户安装

> 本轮 Lead 批准。状态：TODO；T-027 验收后串行实现，verify 通过后才进入 T-029。

- **ID**：T-028
- **标题**：Electron 桌面壳、同源 sidecar 与每用户安装
- **负责 agent**：frontend（Electron 壳）+ backend（同源托管/健康/令牌/进程树接线）；正式测试归 verify
- **改动边界**：frontend 只写 `web/desktop/`，可最小修改 `web/package.json` 与打包配置，渲染层尽量复用现有 `web/dist`；backend 只写 `server/` 内必要接线。pipeline 不改算法，禁止改 `tests/`、环境、现有 venv 或 uv 启动文件。
- **依赖**：T-027 已通过 verify；复用 T-003/T-005 的既有 API/前端基线。T-028 实现 → verify 桌面/API/安装验收 → T-029。
- **输入（4 项）**：`docs/SPEC.md` §7；`docs/DESIGN.md` §11.1；`web/package.json`；`server/app.py`。
- **状态**：TODO

## 冻结契约

1. Electron 主进程/preload/sidecar 管理/打包配置位于 `web/desktop/`；优先加载现有 `web/dist`，不复制或重写 React 视图，不改变既有 API payload、路由、SSE/localStorage 或 demo 隔离。
2. FastAPI 仅绑定 `127.0.0.1` 随机可用端口，同源提供静态页与 `/api`。桌面模式由 Electron 通过环境变量 `STUDYHACK_DESKTOP_TOKEN` 传入每轮随机令牌，后端仅在该模式校验；普通 bat/dev 不设置、不要求令牌。除 `GET /api/health` 外，所有 `/api`、SSE/EventSource、静态文件、video/download 同源请求均校验，接受 HttpOnly cookie `studyhack_desktop_token` 或请求头 `X-StudyHack-Token`；令牌不得进入 URL、日志或产物，不得回退无令牌桌面监听。
3. `GET /api/health` 无需令牌，返回 **200** `{ "status": "ok" }`，且只含 `status` 字段；不加载模型，不泄露路径/硬件/密钥。
4. backend 支持 `--port 0` 与 `--ready-file <temp JSON>`，原子写入 `{"port":实际端口}`；Electron 轮询该文件，设置 cookie 后加载 `http://127.0.0.1:<port>/`。正常退出、主进程崩溃、启动失败、取消和 Windows 会话结束均清理 sidecar 及 Runner/ASR/TTS/FFmpeg 进程树，不得遗留孤儿进程。
5. 桌面内验证 SSE 全量回放与终态、产物 Range 206/416、inline/attachment、`.mp4` 上传上限 **1073741824 字节**及磁盘不足 507；不得以浏览器 dev server 或 mock 替代 Electron 真实路径。
6. 首版为 Windows 每用户安装包，不要求管理员权限；安装目录只读。数据目录默认落在当前用户目录，首次启动允许选择其他可写目录，校验存在/可创建/可写并支持空格与 Unicode；选择持久化，现有 jobs/voices 不得静默丢失或换库。
7. 建立首次启动下载/初始化交互；T-029 验证前，旧环境适配器允许显式设置 `STUDYHACK_PROJECT_ROOT` 指向当前源码与现有 venv 所在项目根，安装包不内置这些源码/venv 环境；不得静默改库、删除 uv 或改写现有 venv。YouDub-Desktop 仅借鉴桌面进程/资源分层，禁止复制代码、视觉 token、标题栏、导航或组件外观。

## 实现接口附录（Lead 批准，前后端据此并行）

1. **桌面令牌模式**：Electron 启动 sidecar 时传入环境变量 `STUDYHACK_DESKTOP_TOKEN`，值为每轮随机令牌；backend 只在该模式启用令牌校验。普通 bat/dev 保持无令牌启动与访问，不要求 cookie 或请求头。
2. **鉴权入口与覆盖**：桌面模式接受 HttpOnly cookie `studyhack_desktop_token` 或 `X-StudyHack-Token` 请求头。除无需令牌的 `GET /api/health` 外，所有 API、SSE/EventSource、静态文件、video 与 download 同源请求都校验；令牌不进入 URL、日志、ready 文件或产物。
3. **端口就绪握手**：backend CLI 支持 `--port 0` 和 `--ready-file <temp JSON>`；绑定实际可用端口后，向指定临时文件原子写 `{"port":实际端口}`。Electron 轮询并读取该文件，设置 HttpOnly cookie `studyhack_desktop_token` 后加载 `http://127.0.0.1:<port>/`。
4. **健康与退出 API**：`GET /api/health` 无需令牌且只返回 `{ "status": "ok" }`。桌面退出调用 `POST /api/shutdown` 时必须携带有效令牌，backend 完成清理后返回 **200**。
5. **退出顺序与进程边界**：Electron 先请求 shutdown 并等待清理/进程结束；等待超时或请求失败时，以 `taskkill /PID <sidecar-pid> /T /F` 兜底。backend 清理 Runner 子进程时保持既有 Job Object/进程树边界，不得绕过或改写。
6. **T-029 前环境适配**：适配器只使用显式 `STUDYHACK_PROJECT_ROOT` 指向当前源码与现有 venv 所在项目根；安装包不内置这些源码/venv 环境。不得自动迁移、改写或删除现有环境，也不得静默切换 jobs/voices 数据库。

## 验收项（verify 在 `tests/` 落地）

1. 命令：`npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:build`。
   - 断言：现有 `web/dist` 构建不回归；Electron 主进程/preload/打包配置齐全；每用户安装产物生成，安装目录只读，渲染层复用既有 dist；安装包不内置当前源码与现有 venv 环境。
2. 命令：`server/.venv/Scripts/python.exe -m pytest -q tests/server/test_desktop_shell_api.py tests/server/test_job_events_api.py tests/server/test_artifacts_api.py tests/server/test_upload_cap_api.py`。
   - 断言：普通 bat/dev 无令牌可用；桌面模式仅随机 loopback 端口可访问，缺失/错误令牌拒绝；cookie 与请求头均覆盖 API、SSE/EventSource、静态文件、video/download；`/api/health` 无需令牌且只返回 `{ "status": "ok" }`；`--port 0` 与 `--ready-file` 原子写出且内容仅为实际端口；`POST /api/shutdown` 校验令牌、清理后返回 200；同源静态页、SSE 全量回放/终态、Range 206/416、1 GiB 边界（1073741824 接收、1073741825 返回 400 `upload_too_large`）及 507 语义保持；令牌不进入 URL、日志、ready 文件或产物。
3. 命令：`server/.venv/Scripts/python.exe -m pytest -q tests/server/test_desktop_process_tree.py tests/server/test_runner_cancel_windows.py`。
   - 断言：正常退出先调用 shutdown 并等待，超时/失败时执行 `taskkill /T /F` 兜底；Windows 真实子进程/孙进程在正常关闭、崩溃、取消、启动失败后均被终止；Runner 既有 Job Object/进程树边界保持；无残留 sidecar/Runner/推理/FFmpeg 进程，后续任务可重启。
4. 命令：`powershell -NoProfile -File tests/web/verify_t028_desktop.ps1`。
   - 断言：以非管理员安装并启动；显式 `STUDYHACK_PROJECT_ROOT` 适配当前源码/现有 venv，未显式指向不改库；默认/自定义数据目录（含空格与 Unicode）可写且安装目录不可写；Electron 读取 ready 文件、设置 HttpOnly cookie 并加载同源页面，真实 SSE、Range 和受控流上传上限验证通过；首次启动初始化可见；退出后进程树清空。
5. 命令：`powershell -NoProfile -File tests/web/verify_t028_desktop_smoke.ps1`。
   - 断言：从打包桌面应用上传 smoke30 并经新 Runner 完成真实全链；预览/下载、SSE 恢复、取消和最终产物可用，不复用旧手工产物；记录安装包、数据目录、ready 文件清理、令牌无泄漏与进程树清理结果。

## 禁止事项

- 禁止 Electron 壳写入 `web/desktop/` 之外，除非任务明确允许的最小构建配置；backend 禁写 `web/`，frontend 禁写 `server/`。
- 禁止改 pipeline 算法、现有 API 字段、demo 隔离、上传上限或文件白名单。
- 禁止固定端口/令牌、无令牌桌面监听、令牌进入 URL/日志/ready 文件/产物、只杀直接子进程、依赖自然退出或掩盖清理失败。
- 禁止复制 YouDub-Desktop 代码或视觉；T-029 验证前禁止删 uv/改现有 venv、隐式切换项目根或静默改库；收口前不得标 DONE。
