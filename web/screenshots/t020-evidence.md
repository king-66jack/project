# T-020 reviewer 打回修复证据

## 范围与修改前后

本轮只处理 reviewer 指定的三项，不重做已通过的工作台、任务库、demo 布局或其他冻结功能。

- `web/src/components/JobProgress.tsx`
  - 修改前：状态徽标、当前阶段、可见百分比、五段分隔线、六个带圆点/图标的阶段徽标同时出现。
  - 修改后：单一状态摘要、一条连续进度轨、六个轻量阶段名。百分比与阶段状态仅保留在 progressbar 的 `aria-valuetext` 和阶段的无视觉隐藏文本中；状态机、SSE 与数据字段未改。
- `web/src/styles.css`
  - 删除 `.progress-stage`、`.progress-percent`、`.tl-dividers`、`.stage-chip`、`.stage-dot` 及移动端百分比字号规则。
  - 阶段标签桌面六列、窄屏三列两行；沿用原有字号、颜色、圆角与动效令牌，未新增视觉令牌。
- `web/screenshots/t020-capture.mjs`
  - 修正验收脚本：先滚动到字幕区，等待滚动稳定，再点击 cue；等待媒体定位和滚动结束后再记录 rect、currentTime 与截图。
  - 可见性按滚动 owner 的裁剪区域计算，避免把导航下方的不可见媒体误判为可见。
  - 场景仅把媒体时间归零以便证明 seek，不重置页顶或页面滚动。
- 未修改 `TaskDetailView.tsx`、`web/demo/App.tsx` 的滚动实现：真实滚动复现证明现有 `scrollIntoView` 能把媒体完整带回可见区。

进度 DOM 证据：

| 指标 | 修改前 | 修改后 |
|---|---:|---:|
| 可见百分比 | 1 | 0 |
| 可见当前阶段摘要 | 1 | 0 |
| 轨分段线 | 5 | 0 |
| 独立阶段徽标 | 6 | 0 |
| 阶段标签 | 6 | 6 |
| 连续轨高度 | 8px | 8px |

媒体未被挤压：桌面视频修改前后均为 `644×361`，390×844 下均为 `364×204`。详情滚动内容高度桌面由 1116 降至 1098，手机由 1670 降至 1639。

## Reference mapping

参考范围：`workspace/reference/YouDub-Desktop/apps/web/src`。只借鉴信息组织原则，不复制代码或具体视觉结构。

| 借鉴原则 | 本项目落点 | 未照搬项 |
|---|---|---|
| 限宽与组距 | `web/src/styles.css` 的 `.view` 使用 1180px 内容上限和 clamp 留白；`.detail-workspace`、`.detail-downloads` 用固定组距分区 | 未照搬参考的 960px 内容宽、28/48px 留白、桌面标题栏或页面标题组合 |
| 窄栏折叠 | 900px 以下详情双栏折为单栏，720px 以下工具区重排，560px 以下阶段标签三列两行、下载单列 | 未照搬桌面 sidebar、collapse 动画、container query 或原生窗口控件 |
| 媒体优先 | `TaskDetailView` 的媒体 pane 在详情工作区 DOM 和网格中优先；16:9 视频尺寸保持不变 | 未照搬参考自定义 VideoPlayer、控件外观、`rounded-xl` 或桌面媒体容器 |
| 产物紧凑 | `ArtifactDownloads` 使用四列/双列/单列紧凑网格；demo 的 `ArtifactTray` 保持独立静态实现 | 未照搬参考的 Surface 文件列表、资源行、图标块或卡片外观 |
| 步骤后置 | demo 的 `DemoProgressRail` 位于媒体与字幕之后；真实详情进度收敛为低高度摘要轨，不再形成步骤卡片墙 | 未照搬参考步骤列表、Disclosure、节点链接或 `completed/total` 展示；真实详情进度位置遵循本项目冻结契约 |
| 字幕与媒体常驻 | 桌面 `.detail-workspace` / `.demo-workspace` 双栏常驻；手机点击 cue 后由既有呈现层滚动逻辑回媒体区 | 未照搬参考的 TextPreview 弹窗、转写编辑器或文件预览结构 |

全局未照搬：Hero、渐变、视觉 token、文案、桌面标题栏、多导航、封面分页、画布、代码及具体卡片外观。

## frontend-design 与 Impeccable 实际使用记录

- `frontend-design`
  - 按本机单用户译制工作台的“扫描、定位、下载”任务制定收敛方案，而不是套用落地页或通用仪表盘。
  - 保留 petrol 地面、gold 主操作、teal 运行、green 成功的既有六色角色和 Azeret Mono/系统 CJK 字体角色。
  - 设计复核：删除大号百分比 hero-metric 和六段徽标堆叠；把 bold 集中在连续进度轨，阶段名退为可读辅助层；未增加装饰、渐变或新动效。
- `impeccable context`
  - 已运行。项目无 PRODUCT.md，按 scoped fix 路径继续，未创建 PRODUCT.md 或改写 DESIGN.md。
- `/polish`
  - 将问题归类为局部层级缺陷与证据缺陷；先修可审计验收路径，再收敛进度 DOM/CSS，保留既有视觉世界。
- `/audit`
  - 人工检查 A11y、Performance、Theming、Responsive、Implementation Integrity：progressbar 保留数值与文字语义，阶段状态有隐藏文本；删除图标和分段 DOM；无新硬编码颜色；390px 无横向溢出；未引入依赖。
  - 机械检测命令：`cd web && "C:/Users/18390/.qoder-cn/skills/impeccable/scripts/impeccable" detect --json src/components/JobProgress.tsx`
  - 结果：`[]`。
- `/critique`
  - `DEGRADED: single-context (no sub-agent tool exposed)`。先做源码与截图的 Assessment A，再运行 detector；未声称双 agent 评审，未在 web 外写 critique snapshot。
  - 修复前重点：#1 状态可见性被重复表达干扰、#8 最小主义失败；修复后状态摘要单一、阶段语义仍完整。键盘、错误、取消、刷新恢复与 demo 隔离未回归。
- `/typeset`
  - 删除 22px 百分比角色，保留 11.5px 状态、11px 阶段名和 1.4 行高；桌面六列、手机三列两行均无标签截断，正文与字幕排版未改。
- `/animate`
  - 未新增动画；保留 180ms 进度填充和既有 cue 定位滚动。正常与 `prefers-reduced-motion: reduce` 均完成真实 Chrome 验证，减少动态时媒体仍完整可见。
- design-review 清单
  - 单一滚动 owner、媒体优先、紧凑产物、层级去重、响应式导航、组件与状态完整性均通过；demo 网络零 API，真实端构建仍无 demo 入口。

## 命令与浏览器场景

环境：真实 Chrome 158 headless，CDP 端口 9222；Vite preview 端口 4173。真实端 API 仅由截图脚本在浏览器内用只读夹具拦截，未改后端。

```bash
cd web && npm run typecheck && npm run build
npm run preview -- --host 127.0.0.1 --port 4173
STUDYHACK_ORIGIN=http://127.0.0.1:4173 node web/screenshots/t020-capture.mjs review-before
STUDYHACK_ORIGIN=http://127.0.0.1:4173 node web/screenshots/t020-capture.mjs review-after
STUDYHACK_ORIGIN=http://127.0.0.1:4173 REDUCED_MOTION=1 node web/screenshots/t020-capture.mjs review-reduced
```

结果：typecheck 通过；一次构建同时产出 `web/dist/` 与 `web/dist/demo/`；三轮浏览器脚本均无 runtime exception，demo API 请求为 0。

移动端定位场景（390×844）：

1. 进入真实详情或独立 demo，等待视频与字幕就绪。
2. 将字幕区滚到滚动 owner 顶部，等待 12 个稳定帧；记录媒体 rect、currentTime 和截图。
3. 此时媒体必须不在 owner 裁剪区可见。
4. 点击第二条 cue，等待 `currentTime > 10` 且滚动稳定。
5. 记录媒体 rect、currentTime、完整可见状态和最终截图。

| 场景 | 点击前媒体 rect / 可见 | 点击前 time | 点击后媒体 rect / 可见 | 点击后 time |
|---|---|---:|---|---:|
| 真实详情 390×844 | `top -188, bottom 16, 364×204` / false | 0 | `top 152, bottom 356, 364×204` / true | 11.989 |
| demo 390×844 | `top -173, bottom 31, 364×204` / false | 0 | `top 166, bottom 370, 364×204` / true | 11.989 |
| 真实详情 1440×1000 | `top 189, bottom 550, 644×361` / true | 0 | `top 189, bottom 550, 644×361` / true | 11.989 |
| demo 1440×1000 | `top 152, bottom 549, 707×397` / true | 0 | `top 152, bottom 549, 707×397` / true | 11.989 |

减少动态模式下，390×844 两个场景的点击后 rect、time 和完整可见结果与上表一致。

## 截图路径

修改前：

- `web/screenshots/t020-review-before/1440x1000-detail.png`
- `web/screenshots/t020-review-before/390x844-detail.png`
- `web/screenshots/t020-review-before/390x844-detail-mobile-seek-before.png`
- `web/screenshots/t020-review-before/390x844-detail-mobile-seek.png`
- `web/screenshots/t020-review-before/390x844-demo-mobile-seek-before.png`
- `web/screenshots/t020-review-before/390x844-demo-mobile-seek.png`
- `web/screenshots/t020-review-before/metrics.json`

修改后（正常动态）：

- `web/screenshots/t020-review-after/1440x1000-detail.png`
- `web/screenshots/t020-review-after/390x844-detail.png`
- `web/screenshots/t020-review-after/1440x1000-detail-seek-evidence-before.png`
- `web/screenshots/t020-review-after/1440x1000-detail-seek-evidence.png`
- `web/screenshots/t020-review-after/1440x1000-demo-seek-evidence-before.png`
- `web/screenshots/t020-review-after/1440x1000-demo-seek-evidence.png`
- `web/screenshots/t020-review-after/390x844-detail-mobile-seek-before.png`
- `web/screenshots/t020-review-after/390x844-detail-mobile-seek.png`
- `web/screenshots/t020-review-after/390x844-demo-mobile-seek-before.png`
- `web/screenshots/t020-review-after/390x844-demo-mobile-seek.png`
- `web/screenshots/t020-review-after/metrics.json`

修改后（减少动态）：

- `web/screenshots/t020-review-reduced/390x844-detail-mobile-seek.png`
- `web/screenshots/t020-review-reduced/390x844-demo-mobile-seek.png`
- `web/screenshots/t020-review-reduced/metrics.json`
