# T-005 前端操作界面

> 修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。

- **ID**：T-005
- **标题**：前端操作界面
- **状态**：DONE
- **负责 agent**：frontend
- **并行组**：G2，与 T-003 并行
- **改动边界**：只写 `web/`；不得写 `server/`、`pipeline/`、`tests/`、`docs/` 或根文件。
- **依赖**：T-004；按 DESIGN 冻结 API 契约与 T-003 并行，不等待后端实现完成。
- **输入**：`docs/DESIGN.md` §7（API）、§8（前端与视觉）；`docs/SPEC.md` §2（用户场景）、§5（输入输出）。

## 目标

以 React + TypeScript + Vite 实现本机单页“上传→音色→SSE 进度→双语 SRT/烧录片预览→下载”，覆盖失败、取消，展示新增 `compress` 阶段，并隔离 api/demo。API/SSE payload 结构不变。

## 验收项

1. 命令：`npm --prefix web ci && npm --prefix web run build`。
   - 断言：依赖可复现安装，TypeScript/Vite 构建成功，无类型错误。
2. 命令：`python -m pytest -q tests/web/test_frontend_flow.py`。
   - 断言：上传、默认 Odette 音色、SSE 阶段/百分比、SRT/视频预览和四类下载主流程完整；`compress` 有明确阶段展示；长文件名/长错误及窄屏布局不破坏操作。
3. 命令：`python -m pytest -q tests/web/test_frontend_states.py`。
   - 断言：上传校验（仅 .mp4；1 GiB=1073741824 上限，超限提示且未发起上传；超限 400 `upload_too_large`）/507、运行失败、SSE 异常、取消确认/取消中/已取消和成功均有可读且可区分状态；前端不得伪造取消终态。
4. 命令：`python -m pytest -q tests/web/test_demo_isolation.py`。
   - 断言：`web/src/api/` 与 `web/src/demo/` client/命名空间独立；demo 为内置只读 job + 本地样片，不上传、不创建真实任务、不写生产事件。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；frontend 禁止在 `web/` 或 `tests/` 新增测试来替代该边界。**

## 禁止事项

- 禁止引入多用户、账号、公网部署或浏览器端大模型。
- 禁止 demo 复用有副作用的生产 client，禁止用远程样片替代本地样片。
- 禁止长任务轮询代替 SSE。
- 禁止变更 API 路径、payload 或产物 kind；仅扩展既有 stage 枚举的 `compress` 展示。
