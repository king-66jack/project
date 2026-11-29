# T-024 demo 独立静态站

- **ID**：T-024
- **标题**：同包双入口 demo 独立站与静态构建隔离
- **状态**：DONE
- **负责 agent**：frontend
- **改动边界**：只写 `web/demo/` 与 `web/vite.config.ts`；不改真实端生产 client/壳、API、数据流、视觉令牌；不加依赖；不改 `server/`、`pipeline/`、`tests/`、`docs/`。
- **依赖**：T-018、T-021；必须先于 T-020。
- **输入**：`docs/SPEC.md` §1、§3.1；`docs/DESIGN.md` §2、§8.2；`docs/tasks/T-018-frontend-progress-demo.md`；`docs/tasks/T-021-frontend-multiview-ia.md`。

## 目标

在同一前端包内建立可独立打开的静态 demo 站，同时保持真实端与 demo 的壳、client、数据和运行时边界完全隔离。

## 契约要点

- 同包双入口：真实端保持现有入口，demo 使用独立 HTML 壳、独立入口与 `/demo/` 路径。
- 一次 `npm run build` 同时产出真实 `dist/` 和静态 `dist/demo/`；demo 脚本、样式与本地样片全部使用相对资源，可由静态文件服务直接打开。
- demo 只使用内置只读 job 与本地样片，零 API、无运行时开关；不得上传、启动真实任务、写生产事件或请求后端。
- 真实端不得出现 demo 入口；backend 零配合，不新增 API、代理或部署运行时。
- 禁止共享生产 client 或生产壳；demo 数据与组件归属独立命名空间。
- 保留现有视觉令牌；不新增依赖。

## 验收项

1. 命令：`cd web && npm run build`。
   - 断言：一次构建同时生成真实 `dist/` 与静态 `dist/demo/`；demo 资源为相对引用，独立壳不引用生产 client；真实端无 demo 入口。
2. 浏览器验证：用静态文件服务直接打开 `dist/demo/` 并检查网络。
   - 断言：demo 页面、只读 job 与本地样片可用；网络请求零 API；无运行时开关，无上传/真实任务/生产事件。
3. 浏览器验证：打开真实端。
   - 断言：真实端无 demo 入口，生产 client 与 API/SSE 行为不回归。
4. 正式自动回归：由 verify 在 T-019 补 demo 网络隔离与独立构建测试；本卡不写测试。

## 完成证据（Lead 确认）

- 独立静态 demo 已落地；独立壳、内置只读 job、本地样片、边界与零 API 实测通过。
- 本卡仅收口独立站与隔离边界；demo 独立站的布局与视觉精修归 T-020。

## 禁止事项

- 禁止写 `web/demo/` 与 `web/vite.config.ts` 之外任何路径；禁止 backend 配合或新增 API/代理。
- 禁止共享生产 client/壳、引入运行时开关、让 demo 请求 API 或在真实端暴露 demo 入口。
- 禁止加依赖、改视觉令牌或把 demo 数据/状态写回生产任务。
