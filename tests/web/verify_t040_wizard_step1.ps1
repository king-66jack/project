#requires -Version 5.1
<#
T-040 wizard step 1 acceptance (verify-only).

Static DOM / source assertions for docs/tasks/T-040-runtime-resolution-wizard-step1.md
"验收 1":

  * ① 运行时目录只读展示 <dd>，无 input/select/选择-恢复默认控件；
    setup.js 不调用 chooseRuntimeDirectory / useRuntimeDirectory / runtime-directory 通道；
  * 旧数据只读提示：有文案、最多 3 条路径、textContent 写入（HTML 转义）、
    无删除/迁移/接管控件；
  * ② checksGate 只读主进程结果，渲染层不重算；
  * 快照 additive 字段 runtimeDirectoryReadOnly / runtimeDirectorySource /
    ignoredRootEnv / legacyDataPaths 存在，且 source 只有三档。

The Electron/CDP packaged run (install-state ①, env-ignored note, legacy notice
appear/disappear, data-directory validation) cannot run unattended here; it is
reported as MANUAL / NOT EXECUTED and is never counted as PASS.

Exit codes: 0 = all executed (static) checks PASS, 1 = at least one FAIL.
Log: tests/.tmp/t040/verify_wizard_step1.log
#>
param()

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$IndexHtml = Join-Path $Repo 'web\desktop\setup\index.html'
$SetupJs = Join-Path $Repo 'web\desktop\setup\setup.js'
$MainTs = Join-Path $Repo 'web\desktop\src\main.ts'
$ProtocolTs = Join-Path $Repo 'web\desktop\src\protocol.ts'
$LogDir = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t040'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'verify_wizard_step1.log'
Set-Content -LiteralPath $LogFile -Value '' -Encoding UTF8

$failures = New-Object System.Collections.ArrayList
$passCount = 0
$staticCount = 0
$manualCount = 0

function Add-Check([bool]$ok, [string]$what, [string]$evidence) {
    $script:staticCount += 1
    $tag = 'FAIL'
    if ($ok) { $tag = 'PASS'; $script:passCount += 1 }
    $line = "$tag $what :: $evidence"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    if (-not $ok) { [void]$failures.Add("$what :: $evidence") }
}

function Add-Manual([string]$what, [string]$why) {
    $script:manualCount += 1
    $line = "MANUAL $what :: NOT EXECUTED -- $why"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

foreach ($path in @($IndexHtml, $SetupJs, $MainTs, $ProtocolTs)) {
    if (-not (Test-Path -LiteralPath $path)) {
        Write-Host "FAIL required file missing :: $path"
        exit 1
    }
}

$html = Get-Content -LiteralPath $IndexHtml -Raw -Encoding UTF8
$setup = Get-Content -LiteralPath $SetupJs -Raw -Encoding UTF8
$main = Get-Content -LiteralPath $MainTs -Raw -Encoding UTF8
$protocol = Get-Content -LiteralPath $ProtocolTs -Raw -Encoding UTF8

$dataStart = $html.IndexOf('data-panel="data"')
$checksStart = $html.IndexOf('data-panel="checks"')
if ($dataStart -lt 0 -or $checksStart -lt 0 -or $checksStart -le $dataStart) {
    Write-Host 'FAIL step-1 panel not found in index.html'
    exit 1
}
$panel = $html.Substring($dataStart, $checksStart - $dataStart)

# ---------------------------------------------------------------- ① 只读 ----

Add-Check ([regex]::IsMatch($panel, '<dd id="runtime-path">')) `
    '1-1 运行时目录以只读 <dd> 展示' 'index.html ① 面板含 <dd id="runtime-path">'
Add-Check ([regex]::IsMatch($panel, '<dd id="models-path">')) `
    '1-2 模型目录以只读 <dd> 展示' 'index.html ① 面板含 <dd id="models-path">'
Add-Check (-not [regex]::IsMatch($panel, '<input[^>]*id="[^"]*(runtime|models)')) `
    '1-3 ① 无运行时/模型 input 控件' '未匹配 <input id="*runtime|models*">'
Add-Check (-not $panel.Contains('<select')) `
    '1-4 ① 无 select 控件' '① 面板无 <select'
Add-Check (-not [regex]::IsMatch($panel, '<button[^>]*id="[^"]*(runtime|models)')) `
    '1-5 ① 无选择/编辑/恢复默认运行时按钮' '未匹配 <button id="*runtime|models*">'
Add-Check (-not $panel.Contains('选择运行时')) `
    '1-6 ① 无“选择运行时”动作' '① 面板不含“选择运行时”'
Add-Check ($panel.Contains('固定在安装目录') -and $panel.Contains('仅 runtime 与 models 可写')) `
    '1-7 ① 只读说明文案' '含“固定在安装目录”“仅 runtime 与 models 可写”'
Add-Check ($panel.Contains('id="runtime-source-note"')) `
    '1-8 安装态 env 已忽略说明位' 'index.html 含 runtime-source-note'

foreach ($forbidden in @('chooseRuntimeDirectory', 'useRuntimeDirectory', 'runtime-directory')) {
    Add-Check (-not $setup.Contains($forbidden)) `
        "1-9 setup.js 不调用运行时目录通道" "未出现 $forbidden"
}
Add-Check ($setup.Contains('wizard.runtimeDirectory')) `
    '1-10 setup.js 只读渲染 runtimeDirectory' 'renderData 取 wizard.runtimeDirectory'
Add-Check ($setup.Contains('wizard.modelsDirectory')) `
    '1-11 setup.js 只读渲染 modelsDirectory' 'renderData 取 wizard.modelsDirectory'
Add-Check ($setup.Contains('已忽略环境变量')) `
    '1-12 安装态忽略 env 可见' 'setup.js 含“已忽略环境变量”说明'

# ------------------------------------------------------------ 旧数据提示 ----

$legacyStart = $panel.IndexOf('id="legacy-data-note"')
$switchStart = $panel.IndexOf('id="switch-warning"')
if ($legacyStart -lt 0 -or $switchStart -le $legacyStart) {
    Add-Check $false '2-1 旧数据只读提示区块存在' 'index.html 未找到 legacy-data-note 区块'
} else {
    $legacy = $panel.Substring($legacyStart, $switchStart - $legacyStart)
    Add-Check ($legacy -match 'hidden') '2-1 旧数据提示默认隐藏' 'legacy-data-note 带 hidden'
    Add-Check ($legacy.Contains('旧版本数据不会被迁移或沿用')) `
        '2-2 旧数据提示文案（不迁移/不沿用）' '含“旧版本数据不会被迁移或沿用”'
    Add-Check ($legacy.Contains('手动删除')) '2-3 只读提示允许手动删除' '含“手动删除”'
    Add-Check (-not $legacy.Contains('<button')) '2-4 提示区无删除/迁移按钮' '区块内无 <button'
    Add-Check (-not $legacy.Contains('<input')) '2-5 提示区无输入控件' '区块内无 <input'
}
Add-Check ($setup.Contains('slice(0, 3)')) '2-6 旧数据最多列 3 条' 'renderLegacyData 使用 slice(0, 3)'
Add-Check ($setup -match 'elements\.legacyNote\.hidden\s*=\s*paths\.length === 0') `
    '2-7 目录不存在则不显示提示' 'legacyNote.hidden = paths.length === 0'
Add-Check ($setup -match 'row\.textContent = item') `
    '2-8 路径以 textContent 写入（HTML 转义）' 'renderLegacyData 使用 textContent'
$legacyFnStart = $setup.IndexOf('function renderLegacyData')
$legacyFnEnd = $setup.IndexOf('function runtimeUsageText')
$legacyFn = ''
if ($legacyFnStart -ge 0 -and $legacyFnEnd -gt $legacyFnStart) {
    $legacyFn = $setup.Substring($legacyFnStart, $legacyFnEnd - $legacyFnStart)
}
Add-Check ($legacyFn.Length -gt 0 -and -not ($legacyFn -match '(?i)delete|migrat|remove')) `
    '2-9 渲染函数无删除/迁移/接管调用' 'renderLegacyData 内无 delete/migrate/remove'

# ------------------------------------------------- checksGate 不重算 ----

Add-Check (-not [regex]::IsMatch($setup, 'checksGate\s*[:=]')) `
    '3-1 setup.js 不构造 checksGate' '未匹配 checksGate 赋值'
$gateAssign = @()
$lines = $setup -split "`r?`n"
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i].Contains('canAdvanceToInstall')) {
        $trimmed = $lines[$i].Trim()
        if (-not ($trimmed -match 'gate\.canAdvanceToInstall' -or $trimmed -match 'wizard\.checksGate\.canAdvanceToInstall')) {
            $gateAssign += ("line {0}: {1}" -f ($i + 1), $trimmed)
        }
    }
}
Add-Check ($gateAssign.Count -eq 0) `
    '3-2 canAdvanceToInstall 只读 main 结果' ($(if ($gateAssign.Count -eq 0) { '全部取自 gate/wizard.checksGate' } else { $gateAssign -join '; ' }))
Add-Check ($setup.Contains('放行判定只读 main 计算的 checksGate')) `
    '3-3 源码注明不二次分类' 'renderChecks 注释保留'

# --------------------------------------------------------- 快照契约字段 ----

Add-Check ($main.Contains('runtimeDirectoryReadOnly: true')) `
    '4-1 快照声明①只读' 'main.ts wizardSnapshot runtimeDirectoryReadOnly: true'
Add-Check ($main.Contains('runtimeDirectory: paths.runtimeRoot') -and $main.Contains('modelsDirectory: paths.modelsRoot')) `
    '4-2 快照两目录来自唯一解析' 'runtimeDirectory/modelsDirectory = resolvePaths 结果'
Add-Check ($main.Contains('ignoredRootEnv: paths.ignoredEnv')) `
    '4-3 快照带 ignoredRootEnv' 'main.ts ignoredRootEnv: paths.ignoredEnv'
Add-Check ($main.Contains('legacyDataPaths,')) `
    '4-4 快照带 legacyDataPaths' 'main.ts legacyDataPaths'
Add-Check ($protocol.Contains("runtimeDirectorySource: 'packaged' | 'env' | 'legacy_default'")) `
    '4-5 source 只有三档' 'protocol.ts 联合类型为 packaged|env|legacy_default'
Add-Check ($main.Contains('runtimeDirectoryDefault: paths.runtimeRoot')) `
    '4-6 无独立“默认运行时目录”来源' 'runtimeDirectoryDefault 恒等于解析结果'

# ----------------------------------------------------- MANUAL / 未执行 ----

Add-Manual '5-1 CDP 安装态①：路径只读且等于 <exeDir>\runtime' `
    '需要打包启动 Electron + CDP，无法在无人值守验收中执行'
Add-Manual '5-2 CDP 安装态：设置 STUDYHACK_RUNTIME_ROOT 后路径不变且出现“已忽略”说明' `
    '需要打包启动 Electron + CDP'
Add-Manual '5-3 CDP 旧数据：预置 %APPDATA%\studyHack\runtime 与 models/jobs/voices 后显示提示，删除后消失' `
    '需要打包启动 Electron + CDP 且写入用户目录'
Add-Manual '5-4 CDP 数据目录仍可改，非法值报错语义不变' `
    '需要打包启动 Electron + CDP'
Add-Manual '5-5 checksGate/ok 与 T-037 基线逐项一致（可安装 FAIL 放行、④ 仍须 ok）' `
    '静态读码无法替代真实报告；由 tests/server/test_t037_runtime_location.py 与人工 CDP 复核'
Add-Manual '5-6 Lead 真机安装态确认①只读、旧数据提示、③装到安装目录' `
    '卡内验收 4 明确为人工项'

$summary = "SUMMARY static PASS $passCount/$staticCount; MANUAL $manualCount (未执行, 不计 PASS); FAIL $($failures.Count)"
Write-Host $summary
Add-Content -LiteralPath $LogFile -Value $summary -Encoding UTF8

if ($failures.Count -gt 0) {
    Write-Host 'RESULT FAIL'
    exit 1
}
Write-Host 'RESULT PASS (static only; CDP/manual items above are NOT executed)'
exit 0
