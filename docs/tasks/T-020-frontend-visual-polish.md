# T-020 前端布局骨架与视觉重做（三视图与 demo 独立站）

- **ID**：T-020
- **标题**：前端布局骨架与视觉重做（统一三视图与 demo 独立站）
- **状态**：DONE
- **负责 agent**：frontend
- **改动边界**：只写 `web/`；允许重排 JSX/CSS、去外层卡、调整状态密度、响应式导航、单一滚动 owner、字幕双栏与双重高亮。布局骨架与滚动 owner 明确属于呈现层。保留现有视觉令牌、路由、状态机、API、数据流、SSE、localStorage 与依赖；不改业务逻辑或功能契约，不改 `server/`、`pipeline/`、`tests/`、`docs/`。
- **依赖**：T-023、T-024；顺序 T-023 → T-024 → T-020。
- **输入**：`docs/SPEC.md` §3.1；`docs/DESIGN.md` §8.1–§8.4；`docs/tasks/T-023-long-subtitle-conversation.md`；`docs/tasks/T-024-demo-site.md`。

## 目标与背景

T-020 已按 Lead 指令完成布局骨架与视觉重做，并由独立 reviewer PASS 收口。T-023 长字幕功能与 T-024 独立静态 demo 均已验收完成；本卡参考 `workspace/reference/YouDub-Desktop/apps/web/src` 的页面布局与逻辑完成三视图及 demo 独立站重做，不得照搬参考实现。

## 契约要点（DESIGN §8.4）

- **呈现层范围**：可重排 JSX/CSS 与组件布局，去除无信息层级的外层卡，重做状态密度、响应式导航、单一滚动 owner、字幕双栏与双重高亮；不得改路由、状态机、API、数据流、SSE、localStorage、依赖或现有视觉令牌。
- **工作台**：上传框不得固定 `208px`，选文件后收缩；顶部说明与导航去重；手机导航持久可见。
- **任务库**：减少面板嵌套，提高任务 ID 与时间可读性；进度不能只有百分比，必须保留阶段与状态；删除键不得争主视觉。
- **任务详情**：进度轨不得挤压视频；去除状态、`100%`、六阶段与横幅的重复表达；媒体预览常驻可见；产物使用紧凑单行/双列容器，不再无限下叠。
- **长字幕**：保留 T-023 的限高与全部交互；桌面端字幕与媒体双栏常驻，移动端点击定位后可见媒体；重新设计英中层级、时间栏宽度与每屏信息密度；保留搜索、命中与当前 cue 双重高亮。
- **单一滚动 owner**：页面壳不得产生第二个长滚动；长字幕、长列表等内容由局部容器承担滚动。
- **参考借鉴边界**：仅借鉴限宽与组距、窄栏折叠、媒体优先、产物紧凑、步骤后置、字幕与媒体常驻。禁止照搬 Hero、渐变、视觉 token、文案、桌面标题栏、多导航、封面分页、画布或具体卡片外观；必须提交 reference mapping，说明每条原则落到本项目的何处。
- **隔离与基线**：保留 T-021 三视图、T-023 长字幕交互、T-024 api/demo 隔离及全部冻结功能；真实端仍无 demo 入口，demo 仍零 API。
- **技能与证据**：使用已安装的 **frontend-design** 与 **Impeccable**（/polish /audit /critique /typeset /animate）自查并留存记录；截图、参考映射与技能记录放提交说明或 PR 描述，不写 `docs/`。

## 验收项

1. 命令：`cd web && npm run typecheck && npm run build`。
   - 断言：类型检查与构建通过；未新增依赖，未改路由、状态机、API、数据流、SSE、localStorage 或现有视觉令牌。
2. 浏览器验证：真实 Chrome 在 **1440×1000** 与 **390×844** 下，对工作台、任务库、任务详情及 demo 独立站至少完成两轮截图迭代。
   - 断言：两轮证据覆盖四个呈现面与两种视口；工作台上传框选文件后收缩且手机导航持久可见；任务库 ID/时间/阶段/状态可读且删除键次要；详情媒体常驻、进度轨不挤压视频、重复进度信息已去除、产物紧凑；长字幕桌面双栏常驻、移动端定位后媒体可见；页面壳无第二个长滚动。
3. design-review：按更新后的 DESIGN §8 审查工作台、任务库、任务详情三视图与 demo 独立站。
   - 断言：单一滚动 owner、媒体优先、紧凑产物、层级去重、响应式导航与组件/状态完整性全部 pass；demo 视觉复核通过且仍零 API，真实端仍无 demo 入口。
4. reference mapping：对照 `workspace/reference/YouDub-Desktop/apps/web/src` 提交借鉴原则与落点。
   - 断言：仅覆盖限宽与组距、窄栏折叠、媒体优先、产物紧凑、步骤后置、字幕与媒体常驻；未照搬禁止项，也未复制代码或具体视觉结构。
5. 技能自查：使用 frontend-design 与 Impeccable 的 /audit、/critique、/polish 等检查项逐项复查。
   - 断言：双技能记录完整；排版、层级、留白、状态密度与响应式呈现成体系；不通过项修复后复查。
6. 正式自动回归由 verify 在 T-019 执行；本卡不写测试，也不以 T-019 的正式测试替代上述真实浏览器视觉验收。

## 收口记录（Lead 批准）

- 独立 reviewer 结论：**PASS**；T-020 状态改为 **DONE**。
- 真实 production 截图：`D:\you-can-do-it\web\screenshots\t020-bottom-balance\production\1440x1000.png` 与 `D:\you-can-do-it\web\screenshots\t020-bottom-balance\production\390x844.png`，验证桌面共同顶边/底边平衡、移动端单栏。
- 当前实现证据：`web/src/styles.css:518` 下载区 `align-self: end`。
- demo 截图不作为 production 证据；正式自动回归仍由 T-019 执行。

## 禁止事项

- 禁止改现有视觉令牌、路由、状态机、API、数据流、SSE、localStorage、依赖或业务逻辑。
- 禁止照搬 YouDub-Desktop 的 Hero、渐变、token、文案、桌面标题栏、多导航、封面分页、画布、代码或具体卡片外观。
- 禁止写 `web/` 之外任何路径（含 `docs/`）；契约变更归 architect。
- 禁止逐功能零碎美化，禁止回退 T-021 三视图、T-023 长字幕交互或 T-024 demo 隔离。
