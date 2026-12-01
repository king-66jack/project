# T-037 向导②放行规则与运行时目录可选

> 2026-12-02 Lead 实测反馈（两条断点属实，直接引用不重探）。状态：TODO（待 Lead 批）；串行依赖 T-034/T-035/T-036 收口。不跑模型，无 GPU 独占；安装态端到端重装为 Lead 手跑。
>
> **2026-12-02 Lead 批准后的取代标注（本卡只保留 ② 放行规则，其余章节部分失效）**：
> - **保留**：契约 1（②放行规则、`checksGate` 分类、`ok` 定义）、契约 2（③完成后自动重检并留在③重试）、契约 8（分卷预检原则）、契约 10（additive 桥方法/通道/`installable` 字段）。
> - **被 T-039/T-040 取代**：契约 3（settings 增 `runtime_directory`）、契约 4（三档解析，含 env>settings>legacy）、契约 5（注入绑定细节以 T-040 为准）、契约 6（①校验 runtime 目录、不得位于安装目录内）、契约 7（已安装后改目录）；运行时与模型根固定为 `<安装目录>\{runtime,models}`，`STUDYHACK_RUNTIME_ROOT` 仅开发态生效，① 不再提供运行时目录选择。
> - **被 T-041 取代**：契约 9 中 `appId=com.studyhack.desktop` 一项；新 appId 为 `com.dubstudio.desktop`，`productName` 统一 DubStudio。**〔2026-12-02 收敛修订〕`userData` 也不再“继续有效”**：T-041 起 `userData=%APPDATA%\DubStudio`，旧 `%APPDATA%\studyHack` 不读取、不迁移、可手工删除；bridge、通道、令牌、旧默认 `%APPDATA%\studyHack\runtime` 兜底继续有效。
> - **被 T-043 取代**：验收 6 的人工端到端重装与并存验证，归 T-043 统一执行与回填；本卡验收 1–5 仍有效，但路径/① 断言改为 T-040 口径。

- **ID**：T-037
- **标题**：②自检按“可安装/非安装”分类放行、③安装后自动重检并留在③重试、settings 增可选 `runtime_directory` 并统一三档解析
- **负责 agent**：frontend（`web/desktop/src/{main,runtime,settings,preload}.ts`、`web/desktop/setup/*`）+ backend（`server/desktop_check.py` 的 `installable` 字段与文案）；正式测试归 verify
- **改动边界**：只写 `web/desktop/src/main.ts`、`web/desktop/src/runtime.ts`、`web/desktop/src/settings.ts`、`web/desktop/src/preload.ts`（仅新增桥方法）、`web/desktop/setup/{setup.js,index.html,setup.css}`、`server/desktop_check.py`（仅 `--check-json` 增可选 `--runtime-root`、item 增 `installable` 布尔、可安装类修复文案）。`server/runtime_bootstrap.py` **不改**（已有 `--runtime-root`，本卡只验收其被正确传参）。不得改 `server/runner/*`、`server/api/*`、`pipeline/`、`web/src/`、`tests/`、`docs/` 其它文件、环境或 lock。
- **依赖**：T-034 冻结契约 2/4/5/7/10（三步向导、通道、`ok` 定义、UNKNOWN≠PASS）；T-035 冻结契约 1/8（三个 runtime venv、分盘独立预检、`--runtime-root` 参数化）；T-036 冻结契约 1/2（runtime 根经 env 注入、python 侧不二次猜目录、解释器顺序写死）。
- **输入（4 项）**：`web/desktop/setup/setup.js:185-256`（②渲染与 `canContinue = report.ok`）；`web/desktop/src/main.ts:289-303,473-475,561-601,767-790,956-968,1051-1090`（check/plan/install、settings 装载、snapshot）；`web/desktop/src/settings.ts`（`data_directory` 读写与校验）；`server/desktop_check.py:151-175,319-348,590-600,677-698`（items/`REQUIRED`/`run_checks`/FAIL 文案）。
- **状态**：TODO

## 断点（现状证据，不推翻）

1. `setup.js:248` `canContinue = !!report && report.ok && state !== 'running'`，`:253-255` 阻断名单含 `required && (FAIL|UNKNOWN)`：`python_runtime`/`model_asr`/`model_tts` FAIL 时“下一步”禁用；而 `desktop_check.py:346,598` 的 recovery 写明“安装向导第③步同意后获取” → **放行条件与修复入口互斥**，用户无法进③执行安装（Lead 属实）。
2. `runtime.ts:88-113 resolveRuntimeRoot` 只有 `STUDYHACK_RUNTIME_ROOT` → `%APPDATA%\studyHack\runtime` 两档；`settings.ts:6-9` 只有 `data_directory`；`main.ts:289-303` 自检/计划/安装全走 `requireRuntimeRoot()` → 运行时固定 C 盘，数据目录已可换盘而运行时不能（Lead 属实）。
3. `main.ts:522-556 summarizeDisk` 已按 `step.writes` 分卷统计（T-035 §8 分盘原则已具备），但 runtime 卷目标由写死的根决定；`main.ts:767-783` 安装成功后 `collectChecks()` 不 ok 时**跳到②**，与“留在③重试”不符。

## 冻结契约

1. **②放行规则（细化 T-034 §4 中“②→③”一跳，不放宽进入工作台）**：
   - **分类真源**：可安装类 = `{python_runtime, model_asr, model_tts}`；其余（`ffmpeg`/`ffprobe`/`gpu`/`vram`/`disk`/`ollama`）为非安装类。
   - 判定在 `main.ts` **一处**计算并随 snapshot 推送 `wizard.checksGate`；`setup.js` 只渲染，**不得**二次实现分类（禁止两套规则）。
   - `nonInstallableBlocking = items.filter(required && status ∈ {FAIL,UNKNOWN} && id ∉ 可安装类)`；`canAdvanceToInstall = !!report && checks.state !== 'running' && nonInstallableBlocking.length === 0`。
   - 可安装类 **FAIL 不阻断**（放行③）；可安装类 **UNKNOWN 仍阻断**——一致性原则沿用 T-034 §10：`UNKNOWN≠PASS`，脚本没跑出结论不等于“装一下就好”，只有确定 FAIL 才是安装动作可修复的。
   - `WARN` 永不阻断（T-034 §5 不变）；`ollama` 仍 `required=false`。
   - 按钮文案按状态切换：无阻断 → “下一步 · 安装计划”；仅可安装类阻断 → “下一步 · 安装所需组件”；存在非安装类阻断 → 禁用 + “按各项‘处理’提示修复后重新检测；不提供跳过”。
   - ② 的 FAIL 文案与放行同源：可安装类 recovery 统一写“第③步勾选同意后自动安装/下载”，非安装类保持“手工修复”。
   - **`ok` 定义与 T-034 §5 完全不变**（`ok = 无 required 项 FAIL/UNKNOWN`）；④与进工作台仍以 `report.ok===true` 为准。本卡只放开“②→③”，**没有**把任何 FAIL 变成 PASS。
2. **③完成后自动重检**：安装 `succeeded` → 立即 `collectChecks()`。
   - `report.ok===true` → 写 onboarding + 进④（`main.ts:767-776` 现状保持）。
   - 否则**留在③**：`state=succeeded` + `notice` 列出剩余未通过项；剩余项全为可安装类 → 主按钮“重试安装”（重新 plan→consent→install）；含非安装类 → 主按钮“返回第②步按提示修复”。全程不写完成标记、不启动 sidecar、**无跳过入口**。
3. **settings 增 `runtime_directory`（additive，`schema_version` 保持 1）**：
   - `DesktopSettings.runtime_directory?: string`（绝对路径）；缺失 = 旧机器。
   - 读取：缺失 → 按契约 4 的旧默认回退，不报错；字段存在但非绝对路径/类型错 → `settings_invalid`（不静默重置、不静默忽略）。
   - 写入：沿用原子写，**必须**同时保留 `data_directory`；新装默认 `<数据目录>\runtime`，① 首次进入时预填并提示“可改”。
   - 不升 `schema_version`；老构建读到多余字段忽略即可。
4. **运行时根解析（单一真源，只在 `runtime.ts` 实现一次）**：优先级 `STUDYHACK_RUNTIME_ROOT`（非空、须绝对）> `settings.runtime_directory` > 旧默认 `%APPDATA%\studyHack\runtime`（无 `APPDATA` 回退 `~/studyHack/runtime`）；返回 `{ok, value, source: 'env'|'settings'|'legacy_default'}`；env 为相对路径仍按 `runtime_root_invalid` 明确失败。
   消费方**全部**走同一函数：sidecar 环境注入、`requireRuntimeRoot()`（自检/计划/安装 argv）、`wizard.runtimeDirectory`/`runtimeDirectorySource`、③disk 分卷目标。**禁止任何第二处拼该路径**。
5. **注入绑定**：sidecar 子进程 `STUDYHACK_RUNTIME_ROOT` = 解析结果（env 已设时即 env 值）；`server/runner/context.py`、`server/api/deps.py` 一行不改——T-036 解释器顺序（runtime→dev→missing）不变，asr/tts 自动跟随新根。
6. **①校验 runtime 目录**：输入须为绝对路径；`mkdir` + 可写探针（复用 settings.ts 的 tmp 探针）；不得位于安装目录内（`isInside(installRoot, …)`）；允许在数据目录内（默认即 `<数据目录>\runtime`）。错误码固定 `runtime_directory_empty`/`runtime_directory_invalid`/`runtime_directory_unwritable`/`runtime_directory_in_install`。env 覆盖时该行只读展示并注明“由 STUDYHACK_RUNTIME_ROOT 覆盖”。
7. **已安装后改目录**：旧根下存在 `<old>/{server,asr,tts}/Scripts/python.exe` 任一 → 视为“未安装环境”。UI 必须显式警告“将视为未安装，需重新安装依赖与模型（约 11G 环境 + 15G 模型）”，并要求**二次确认**（复选框，未勾选提交禁用，同 `acknowledge-switch` 模式）。确认后**不迁移、不删除**旧目录；新目录按未安装走 ②→③。
8. **磁盘预检**：runtime 根与数据目录**各自独立**求剩余空间（T-035 §8）；③计划中 runtime 步骤保持 `writes:'runtime_root'`，并断言 `plan.runtime_root === settings 解析结果`。②的 `disk` 项语义**不变**（只查数据目录）。
9. **冻结项**：`appId=com.studyhack.desktop`、`productName=studyHack`、`userData`（`settings.json` 仍在 userData）、bridge 名、既有 8 通道、T-034 新增 6 通道的名称与 payload、`ok` 定义、T-028 令牌/ready-file/进程树全部不动。
10. **新增（additive，只增不改，名称与 payload 在此冻结）**：桥方法 `chooseRuntimeDirectory(): Promise<string|null>`、`useRuntimeDirectory(directory: string, accepted: boolean): Promise<SetupSnapshot>`；IPC 通道 `studyhack:setup:runtime-directory`（invoke `{directory, accepted}` → `SetupSnapshot`）。`SetupSnapshot.wizard` 增 `runtimeDirectorySource`、`runtimeMigrationRequired`、`checksGate`。`desktop_check.py` 报告 item 增 `installable: boolean`（`id` 集合与 `status` 取值不变）；`--check-json` 增可选 `--runtime-root`（仅用于计划/磁盘预检与文案，不改检查项语义与 `ok`）。

## 涉及文件（写边界，超出即违规）

1. `web/desktop/src/settings.ts`：`runtime_directory` 读写（缺失容错）、`writeSettings(settingsPath, {dataDirectory, runtimeDirectory})`、`validateRuntimeDirectory()`（契约 6）。
2. `web/desktop/src/runtime.ts`：`resolveRuntimeRoot({env, appDataDirectory, settingsRuntimeDirectory})` 三档 + `source`；原 `defaultRuntimeRoot()` 降为 legacy 档语义，不改解释器探测与 sidecar 启动逻辑。
3. `web/desktop/src/main.ts`：`INSTALLABLE_CHECK_IDS` 常量与 `checksGate` 计算（报告缺 `installable` 字段时按常量回退）；`requireRuntimeRoot()` 传入 settings 值；sidecar 注入沿用解析结果；`studyhack:setup:runtime-directory` handler（校验→写 settings→清 plan/consent/check 缓存）；`wizardStep='install'` 分支改按契约 2 留在③；装载 settings 时把 `runtime_directory` 与 source 纳入 snapshot。
4. `web/desktop/src/preload.ts`：仅新增上述两个方法映射，既有方法签名不变。
5. `web/desktop/setup/index.html` + `setup.css` + `setup.js`：①新增运行时目录行（显示/选择/编辑/恢复默认 `<数据目录>\runtime` / 迁移警告 + 确认复选框）；②`checks-next` 文案与 gate 渲染、阻断文案；③“重试安装 / 返回第②步”。`renderChecks`/`renderPlan` 一律读 `checksGate`，不得本地重算。
6. `server/desktop_check.py`：`run_checks(..., runtime_root=None)` 透传到计划/磁盘预检与文案；item 增 `installable`；可安装类 recovery 文案改为与放行同源；`ok` 计算保持原样。
7. **允许新增测试**（归 verify 落 `tests/`，本卡不写）：`tests/server/test_t037_runtime_location.py`、`tests/web/verify_t037_wizard_gating.ps1`。

## 实现要点

1. `checksGate` 结构固定：`{installableFail: string[], nonInstallableFail: string[], unknown: string[], canAdvanceToInstall: boolean, nextLabel: string}`；`nextLabel` 只取上面三档文案，UI 不拼字符串。
2. 旧机器首入提示：settings 无 `runtime_directory` 时 ① 显示 legacy 根 + 一行“旧版默认在 C 盘（%APPDATA%），建议改到数据目录同盘”，并给“改用 `<数据目录>\runtime`”一键按钮（仅预填，提交才落盘）。
3. 改目录后必须清 `installPlan`/`consent`/`checkReport` 缓存并回①/②，避免旧 `plan_id` 与新根不一致。
4. `plan_id`/consent 语义不变：根变了 → 旧计划失效，`startInstall` 仍以 `plan_mismatch`/`consent_required` 拒绝。
5. 中文文案固定关键词：可安装类“第③步勾选同意后可自动安装/下载”；迁移警告“将视为未安装，需要重新安装”；便于 verify 断言。

## 验收（verify 落地；未执行不得计 PASS）

1. **向导门禁（PS1 + CDP）**：`powershell -NoProfile -File tests/web/verify_t037_wizard_gating.ps1`
   - a) 构造三项可安装 FAIL（清空/指向空 runtime 根 + 空 models 目录）：②“下一步”**可用**、文案“下一步 · 安装所需组件”、可进③；
   - b) 临时隐藏 ffmpeg（改名 `ffmpeg.exe.off`）：②“下一步”**禁用**并给修复指引；恢复后可用；
   - c) 自检脚本异常/超时导致 UNKNOWN：仍禁用（与 T-034 一致）；
   - d) `vram` WARN（介于阈值）：不阻断；
   - e) 以 dry-run/注入成功的执行器跑完③：自动重检 → 全绿进④且写 onboarding；仍缺模型时**留在③**、notice 列出剩余项、可见重试、无跳过、onboarding 未写、sidecar 未启动。
2. **四处路径一致**：设 `settings.runtime_directory = <临时根>` 后断言四处全部相等：③ plan 的 `runtime_root`、install argv 的 `--runtime-root`、②自检 CLI 的 `--runtime-root`、sidecar env `STUDYHACK_RUNTIME_ROOT`；并断言 env 已设时四处均等于 env 值且 `source==='env'`。
3. **旧机器回退**：写 legacy `settings.json`（仅 `data_directory`）→ `snapshot.wizard.runtimeDirectory === %APPDATA%\studyHack\runtime` 且 `runtimeDirectorySource==='legacy_default'`，① 显示可改提示但不报错；改目录写回后文件含两字段、`data_directory` 未被改动。
4. **pytest**：`server/asr/.venv/Scripts/python.exe -m pytest -q tests/server/test_t037_runtime_location.py`
   - 先 `npm --prefix web run desktop:compile`，用 `node` 加载 `web/build/settings.js`：legacy 读取 → `runtime_directory` 为 undefined；写回 → 两字段齐全、无 `.tmp` 残留；非法字段 → `settings_invalid`；
   - 优先级：env 非空 → `source=env`（相对路径 → `runtime_root_invalid`）；env 空 + settings → `source=settings`；两者皆无 → `source=legacy_default`；返回值与预期路径**完全相等**（不允许二次猜）；
   - `desktop_check --check-json --runtime-root X`：9 个 `id` 集合不变、`status` 四值不变、三项 `installable=true` 其余 `false`、同一输入下 `ok` 值与改动前一致；
   - 断言 `runtime_bootstrap` 的 `--runtime-root` 参数被计划/安装瞬间一致传入（不改该文件，只断言传参）。
5. **构建不回归**：`npm --prefix web run typecheck && npm --prefix web run build && npm --prefix web run desktop:compile`
   - 断言：typecheck 通过；`appId`/`productName`/`userData` 未变；既有 8 通道 + T-034 六通道名与 payload 未变；新增 1 通道名与 payload 与契约 10 一致；`web/src` 未改。
6. **人工（Lead 执行）**：真机把运行时目录设到 D 盘（与数据目录同盘），走 ②→③ 重装（跑模型，独占 GPU），并验证旧 C 盘 runtime 未被自动删除。verify 报告须标“人工/未执行”，未执行不得计 PASS。

## 禁止事项

- 禁止把可安装类 FAIL 当 PASS（`ok` 定义不变；进④/工作台仍须 `ok===true`）；禁止放行非安装类 FAIL 与任何 UNKNOWN；禁止提供“跳过进入”或等效开关。
- 禁止在 `setup.js` 二次实现分类/放行判定；禁止把 gate 文案拼在渲染层。
- 禁止第二处拼 runtime 路径；禁止 python 侧读 `settings.json` 自猜数据目录/运行时根（T-036）；禁止改 `context.py`/`deps.py` 解析顺序或回退分支。
- 禁止自动迁移或删除旧 runtime 目录；禁止静默落回 C 盘、静默忽略用户设置或静默重置 `settings.json`。
- 禁止改 `appId`/`productName`/`userData`/既有通道语义/T-034 六通道 payload/T-028 契约；禁止改 `web/src/`、`server/api/`、`server/runner/`、`pipeline/`；禁止本卡落盘 `tests/`。
- 禁止无同意触发下载/安装；禁止编造人工验证或 CDP 证据。

## 开放问题（默认值已填；实现按默认值落地，Lead 可改）

1. **UNKNOWN 放行口径**：默认沿用 T-034 §10——可安装类与非安装类 UNKNOWN **都阻断**。若 Lead 认为“自检脚本异常”也应允许进③重装，需放宽为“可安装类 UNKNOWN 进③并在③重检”，但会削弱 `UNKNOWN≠PASS`。
2. **runtime 与数据目录同盘是否强制**：默认**仅默认同盘**（`<数据目录>\runtime`），不强制；强制会挡住“程序/数据分盘”的既有用户。若需强制，改为 ① 的 WARN 级提示并可继续。
3. **旧机器老路径是否迁移**：默认只提示可改、不迁移。是否提供“搬移 runtime 到新目录”命令（5+6GB 复制与 venv 可重定位风险）另立卡。
4. **旧 runtime 残留清理**：改目录后不删旧目录（约 11GB），默认只给纯文本路径告知；是否在 ① 提供“打开旧目录”按钮由 Lead 定。
