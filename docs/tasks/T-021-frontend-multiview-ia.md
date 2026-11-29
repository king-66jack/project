# T-021 前端多视图信息架构（工作台/任务库/任务详情）

- **ID**：T-021
- **标题**：前端三视图信息架构与导航/刷新恢复
- **状态**：DONE
- **负责 agent**：frontend
- **改动边界**：只写 `web/`；仅调整视图、导航与呈现层。不改 API client、数据流、SSE、localStorage、视觉令牌；不加依赖；不改 `server/`、`pipeline/`、`tests/`、`docs/`。
- **依赖**：T-018。
- **输入**：`docs/SPEC.md` §3.1、§5、§6；`docs/DESIGN.md` §8.1–§8.4；`docs/tasks/T-018-frontend-progress-demo.md`。

## 目标

将前端从单页长滚动工作区改为三个职责清晰、可独立刷新和通过浏览器历史恢复的视图，同时保留全部已冻结功能与现有视觉基线。

## 契约要点

- **工作台**：创建任务，承载上传、音色选择/管理与提交；创建成功进入任务详情。
- **任务库**：展示历史任务、状态/阶段/百分比；点击任一任务进入该任务详情；终态任务删除规则不变。
- **任务详情**：展示单任务进度、SSE 恢复、取消、字幕/视频预览与四类产物下载。
- 三个视图均有独立可刷新 URL/深链接；创建成功或点击历史任务必须进入详情，浏览器前进/后退与刷新后恢复到对应视图/任务。
- 删除当前详情任务后清除 `studyhack.last_job_id` 并回任务库；404 沿用清除键并回工作台上传态。历史删除仅终态可用，非终态仍提示 409 `job_not_deletable`。
- 不得恢复单页长滚动或卡片堆叠。参考图只借鉴信息组织、导航与页面职责，不照搬文案、视觉或结构；保留现有配色、字体、风格及全部冻结功能。

## 验收项

1. 命令：`cd web && npm run typecheck && npm run build`。
   - 断言：类型检查与构建通过；三视图路由/导航可用，无新增依赖。
2. 正式自动回归：由 verify 在 T-019 补跑 `python -m pytest -q tests/web/`；本卡不写测试，以 Lead 批准的真实浏览器验收收口。
3. 浏览器验证：创建工作台、任务库、任务详情三条视图及任务跳转。
   - 断言：创建成功/点击历史任务均进入详情；前进、后退、刷新与详情深链接恢复正确；历史删除和删除后的回落正确；SSE 全量回放恢复进度不回归；无单页长滚动或卡片堆叠。

## 完成证据（Lead 批准）

- frontend 真实 Chrome 两轮截图验收通过；三视图信息架构获准作为 T-023/T-024/T-020 的精修基线。
- 截图：`workspace/ui_shots/layout_before_desktop.png`、`workspace/ui_shots/layout_after_desktop.png`、`workspace/ui_shots/layout_after_mobile.png`、`workspace/ui_shots/layout_after_failure.png`，以及 `workspace/ui_shots/t021_workbench_desktop.png`、`t021_library_desktop.png`、`t021_detail_desktop.png`、`t021_detail_mobile.png`。
- `npm run typecheck` 与 `npm run build` 通过；正式 `tests/web/` 自动回归由 verify 在 T-019 补。

## 禁止事项

- 禁止改 API client、数据流、SSE、localStorage 或视觉令牌；禁止加依赖。
- 禁止照搬参考图文案、视觉或结构；禁止改现有配色、字体、风格及冻结功能。
- 禁止写 `web/` 之外路径；禁止在本卡改测试（由 verify 在 T-019 补）。
