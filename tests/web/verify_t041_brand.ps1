#requires -Version 5.1
<#
T-041 品牌与 appId 验收（verify-only，静态 / 构建元数据级；不跑真实安装、不跑真实打包启动）。

对 docs/tasks/T-041-brand-appid.md「验收 1」「验收 3（静态部分）」的可离线部分做断言：

  1. web/desktop/electron-builder.yml：appId=com.dubstudio.desktop、productName=DubStudio、
     nsis.include 仍指向 desktop/installer.nsh、快捷方式/卸载名 DubStudio、artifactName 与
     NSIS 关键项（perMachine=false / allowElevation=false）未变；无旧 appId/productName。
  2. web/desktop/src/main.ts：PRODUCT_NAME='DubStudio' 与 APP_ID 与 yml 同源、
     userData=<appData>\DubStudio（app.setPath('userData', ...) 且在 ready 前）、
     无硬编码盘符、BrowserWindow 标题用 PRODUCT_NAME 常量、日志恰好打印一次 userData=、
     窗口/对话框 title 行不含 studyHack、settings/onboarding 只从新 userData 读。
  3. 可见文案：setup/index.html、setup.js、web/index.html、web/src 中用户可见品牌为 DubStudio，
     非冻结标识处不出现 studyHack（大小写不敏感）。
  4. 内部标识零改动：studyhack: / studyHackDesktop / STUDYHACK_ / studyhack.last_job_id
     在 web/（排除 node_modules、dist、release）中的出现次数与基线一致。
     口径说明：STUDYHACK_ 源内基线为 68；卡内 122 = 68 + 旧构建产物
     release/win-unpacked/resources/{server,pipeline} 的 54，脚本对两者分别报告。
  5. web/package.json 的 name/productName 如实报告（不强制改，不判 FAIL）。

不可离线执行的项（真实打包启动、userData 实测、首启生成 settings/onboarding、
旧 %APPDATA%\studyHack 不被读取且哈希不变、新旧版并存安装/卸载）一律 MANUAL / NOT EXECUTED，
绝不计 PASS。release/ 下已有产物按「旧产物 / 不计 PASS」报告，不据此判产品 FAIL。

参数（用于反向自检，不改变默认行为）：
  -RepoRoot            仓库根；默认取本脚本上两级。
  -ElectronBuilderFile 覆盖 electron-builder.yml 路径（反向自检用副本）。
  -MainTsFile          覆盖 main.ts 路径。

退出码：0 = 全部已执行项 PASS；1 = 至少一项 FAIL。
日志：tests/.tmp/t041/verify_brand.log
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = '',
    [string]$ElectronBuilderFile = '',
    [string]$MainTsFile = ''
)

$ErrorActionPreference = 'Stop'
# 统一 UTF-8 输出，避免中文 PASS/FAIL 行在控制台与日志中出现乱码。
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }

if ($RepoRoot -eq '') {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
}
$Repo = $RepoRoot

$ConfigPath = $ElectronBuilderFile
if ($ConfigPath -eq '') { $ConfigPath = Join-Path $Repo 'web\desktop\electron-builder.yml' }
$MainPath = $MainTsFile
if ($MainPath -eq '') { $MainPath = Join-Path $Repo 'web\desktop\src\main.ts' }

$SetupHtmlPath = Join-Path $Repo 'web\desktop\setup\index.html'
$SetupJsPath = Join-Path $Repo 'web\desktop\setup\setup.js'
$WebIndexPath = Join-Path $Repo 'web\index.html'
$WebSrcPath = Join-Path $Repo 'web\src'
$WebRoot = Join-Path $Repo 'web'
$PkgPath = Join-Path $Repo 'web\package.json'
$InstallerNsh = Join-Path $Repo 'web\desktop\installer.nsh'
$ReleaseDir = Join-Path $Repo 'web\desktop\release'
$UnpackedDir = Join-Path $ReleaseDir 'win-unpacked'

$LogDir = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t041'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'verify_brand.log'
Set-Content -LiteralPath $LogFile -Value '' -Encoding UTF8

$passCount = 0
$failCount = 0
$infoCount = 0
$manualCount = 0
$failures = New-Object System.Collections.ArrayList

function Write-Line([string]$tag, [string]$what, [string]$evidence) {
    $line = "$tag $what :: $evidence"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Add-Check([bool]$ok, [string]$what, [string]$evidence) {
    if ($ok) {
        $script:passCount += 1
        Write-Line 'PASS' $what $evidence
    } else {
        $script:failCount += 1
        [void]$script:failures.Add("$what :: $evidence")
        Write-Line 'FAIL' $what $evidence
    }
}

function Add-Info([string]$what, [string]$evidence) {
    $script:infoCount += 1
    Write-Line 'INFO' $what $evidence
}

function Add-Manual([string]$what, [string]$why) {
    $script:manualCount += 1
    Write-Line 'MANUAL' $what "NOT EXECUTED -- $why"
}

function Read-Text([string]$Path) {
    return [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)
}

function Count-Literal([string]$Text, [string]$Literal) {
    return ([regex]::Matches($Text, [regex]::Escape($Literal))).Count
}

function Test-BinaryFile([string]$Path) {
    $stream = $null
    try {
        $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
        $probe = New-Object byte[] 8192
        $read = $stream.Read($probe, 0, $probe.Length)
        for ($i = 0; $i -lt $read; $i++) {
            if ($probe[$i] -eq 0) { return $true }
        }
        return $false
    } catch {
        return $true
    } finally {
        if ($null -ne $stream) { $stream.Dispose() }
    }
}

# 只遍历未排除的目录（不进入 node_modules/dist/release），与 grep 口径一致。
function Get-ScopedFiles([string]$Root, [string[]]$ExcludeDirs) {
    $result = New-Object System.Collections.ArrayList
    $stack = New-Object System.Collections.Stack
    $stack.Push($Root)
    while ($stack.Count -gt 0) {
        $current = $stack.Pop()
        $entries = $null
        try { $entries = [IO.Directory]::GetFileSystemEntries($current) } catch { continue }
        foreach ($entry in $entries) {
            if ([IO.Directory]::Exists($entry)) {
                $name = [IO.Path]::GetFileName($entry)
                if ($ExcludeDirs -contains $name) { continue }
                $stack.Push($entry)
            } else {
                [void]$result.Add($entry)
            }
        }
    }
    return $result
}

function Get-IdentifierCounts([string]$Root, [string[]]$Patterns, [string[]]$ExcludeDirs) {
    $counts = @{}
    foreach ($pattern in $Patterns) { $counts[$pattern] = 0 }
    $files = Get-ScopedFiles -Root $Root -ExcludeDirs $ExcludeDirs
    foreach ($file in $files) {
        if (Test-BinaryFile -Path $file) { continue }
        $text = Read-Text -Path $file
        foreach ($pattern in $Patterns) {
            $counts[$pattern] = $counts[$pattern] + (Count-Literal -Text $text -Literal $pattern)
        }
    }
    return $counts
}

# 允许保留旧名的冻结标识（bridge / IPC 通道前缀 / localStorage 键）。
$AllowedIdentifierPattern = 'studyHackDesktop|studyhack:|studyhack\.last_job_id|studyhack\.subtitleConversation'

function Get-StrayLegacyLines([string]$Text) {
    $stripped = [regex]::Replace($Text, $AllowedIdentifierPattern, '', 'IgnoreCase')
    $stray = New-Object System.Collections.ArrayList
    foreach ($line in ($stripped -split "`r?`n")) {
        if ([regex]::IsMatch($line, 'studyhack', 'IgnoreCase')) { [void]$stray.Add($line.Trim()) }
    }
    return $stray
}

foreach ($required in @($ConfigPath, $MainPath)) {
    if (-not (Test-Path -LiteralPath $required)) {
        Write-Line 'FAIL' 'required file' "missing: $required"
        Write-Host 'RESULT: FAIL (1 failing check, 0 passed)'
        exit 1
    }
}

$yml = Read-Text -Path $ConfigPath
$main = Read-Text -Path $MainPath
$mainLines = $main -split "`r?`n"

Write-Line 'SECTION' 'electron-builder.yml 品牌与 NSIS' $ConfigPath

# ---------------------------------------------------- 1. electron-builder.yml --

$appIdMatch = [regex]::Match($yml, '(?m)^appId:\s*(\S+)\s*$')
$appId = $appIdMatch.Groups[1].Value
Add-Check ($appId -eq 'com.dubstudio.desktop') 'electron-builder.appId' "appId=$appId (期望 com.dubstudio.desktop)"

$productNameMatch = [regex]::Match($yml, '(?m)^productName:\s*(.+?)\s*$')
$productName = $productNameMatch.Groups[1].Value
Add-Check ($productName -eq 'DubStudio') 'electron-builder.productName' "productName=$productName (期望 DubStudio)"

$oldAppIdLine = [regex]::IsMatch($yml, '(?m)^appId:\s*com\.studyhack\.desktop')
Add-Check (-not $oldAppIdLine) 'electron-builder 无旧 appId 配置值' 'appId 行非 com.studyhack.desktop（注释中提及旧 appId 属文档说明，不计 FAIL）'
Add-Check (-not [regex]::IsMatch($yml, '(?m)^productName:\s*\S*studyhack')) 'electron-builder 无旧 productName 残留' 'productName 非 studyHack'

$includeMatch = [regex]::Match($yml, '(?m)^\s+include:\s*(\S+)\s*$')
$includeValue = $includeMatch.Groups[1].Value
Add-Check ($includeValue -eq 'desktop/installer.nsh') 'nsis.include 仍指向 installer.nsh' "include=$includeValue (期望 desktop/installer.nsh)"
Add-Check (Test-Path -LiteralPath $InstallerNsh) 'installer.nsh（T-038 ACL 载荷）存在' $InstallerNsh

$shortcutMatch = [regex]::Match($yml, '(?m)^\s+shortcutName:\s*(.+?)\s*$')
$shortcut = $shortcutMatch.Groups[1].Value
Add-Check ($shortcut -eq 'DubStudio') 'nsis.shortcutName' "shortcutName=$shortcut (期望 DubStudio)"

$uninstMatch = [regex]::Match($yml, '(?m)^\s+uninstallDisplayName:\s*(.+?)\s*$')
$uninstallName = $uninstMatch.Groups[1].Value
Add-Check ($uninstallName -eq 'DubStudio') 'nsis.uninstallDisplayName' "uninstallDisplayName=$uninstallName (期望 DubStudio)"

$artifactMatch = [regex]::Match($yml, '(?m)^\s+artifactName:\s*(\S+)\s*$')
$artifact = $artifactMatch.Groups[1].Value
Add-Check ($artifact -like 'DubStudio-$*') 'win.artifactName 维持 DubStudio' "artifactName=$artifact"

Add-Check ([regex]::IsMatch($yml, '(?m)^\s+perMachine:\s*false\s*$')) 'nsis.perMachine 未变' 'perMachine: false'
Add-Check ([regex]::IsMatch($yml, '(?m)^\s+allowElevation:\s*false\s*$')) 'nsis.allowElevation 未变' 'allowElevation: false'
$copyrightLine = [regex]::Match($yml, '(?m)^copyright:.*$').Value
Add-Check ($copyrightLine -match 'DubStudio') 'copyright 用户可见串含 DubStudio' $copyrightLine

Write-Line 'SECTION' 'main.ts 品牌常量 / userData / 窗口标题' $MainPath

# ------------------------------------------------------------- 2. main.ts ----

$productConstMatch = [regex]::Match($main, "const PRODUCT_NAME = '([^']+)'")
$productConst = $productConstMatch.Groups[1].Value
Add-Check ($productConst -eq 'DubStudio') 'main.ts PRODUCT_NAME' "PRODUCT_NAME='$productConst'"

$appIdConstMatch = [regex]::Match($main, "const APP_ID = '([^']+)'")
$appIdConst = $appIdConstMatch.Groups[1].Value
Add-Check ($appIdConst -eq $appId) 'main.ts APP_ID 与 yml 同源' "APP_ID='$appIdConst' / yml appId=$appId"
Add-Check ($productConst -eq $productName) 'PRODUCT_NAME 与 productName 同源' "main.ts=$productConst / yml=$productName"

$setNameOk = [regex]::IsMatch($main, 'app\.setName\(PRODUCT_NAME\)')
Add-Check $setNameOk 'app.setName(PRODUCT_NAME)' 'setName 使用常量（决定 Electron 默认目录名）'

$appDataOk = ([regex]::IsMatch($main, "safePath\('appData'") -or [regex]::IsMatch($main, "app\.getPath\('appData'\)"))
Add-Check $appDataOk 'main.ts appData 来源' "safePath('appData' / app.getPath('appData') 出现"

$userDataJoinOk = [regex]::IsMatch($main, 'path\.join\(appDataDirectory,\s*PRODUCT_NAME\)')
Add-Check $userDataJoinOk 'userData = <appData>\DubStudio' 'path.join(appDataDirectory, PRODUCT_NAME)'

$userDataSetOk = [regex]::IsMatch($main, "app\.setPath\('userData',\s*userDataDirectory\)")
Add-Check $userDataSetOk "app.setPath('userData', userDataDirectory)" '显式固定 userData，未指向旧目录'

$readyIdx = $main.IndexOf('app.whenReady')
$lockIdx = $main.IndexOf('requestSingleInstanceLock')
$setIdx = if ($userDataSetOk) { $main.IndexOf("app.setPath('userData'") } else { -1 }
$beforeReady = ($setIdx -ge 0) -and ($readyIdx -gt $setIdx) -and ($lockIdx -gt $setIdx)
Add-Check $beforeReady 'userData 在 app ready 之前设置' "setPath@$setIdx < whenReady@$readyIdx / lock@$lockIdx"

$settingsFromUserData = [regex]::IsMatch($main, "settingsPath = path\.join\(userDataDirectory,\s*'settings\.json'\)")
Add-Check $settingsFromUserData 'settings.json 只从新 userData 读取' "settingsPath = path.join(userDataDirectory, 'settings.json')"

$onboardingFromUserData = [regex]::IsMatch($main, 'onboardingPath = path\.join\(userDataDirectory, ONBOARDING_FILE\)')
Add-Check $onboardingFromUserData 'onboarding.json 只从新 userData 读取' 'onboardingPath = path.join(userDataDirectory, ONBOARDING_FILE)'

$driveLetter = [regex]::IsMatch($main, '[A-Za-z]:\\')
Add-Check (-not $driveLetter) 'main.ts 无硬编码盘符' '未匹配 [A-Za-z]:\(盘符)'

$defaultDataOk = [regex]::IsMatch($main, 'defaultDataDirectory = path\.join\(.*PRODUCT_NAME\)')
Add-Check $defaultDataOk '默认数据目录随品牌（<home>\DubStudio）' 'defaultDataDirectory = path.join(..., PRODUCT_NAME)'

$windowTitleOk = [regex]::IsMatch($main, 'title:\s*`\$\{PRODUCT_NAME\}')
Add-Check $windowTitleOk 'BrowserWindow 标题使用 PRODUCT_NAME 常量' 'title: ${PRODUCT_NAME} · 中文配音工作台'

$titleLines = New-Object System.Collections.ArrayList
for ($i = 0; $i -lt $mainLines.Length; $i++) {
    if ($mainLines[$i] -match 'title:') { [void]$titleLines.Add("$($i + 1):$($mainLines[$i].Trim())") }
}
$badTitle = @($titleLines | Where-Object { $_ -match 'studyhack' })
Add-Check ($badTitle.Count -eq 0) '窗口/对话框 title 行不含 studyHack' "$($titleLines.Count) 个 title 行，$($badTitle.Count) 处 studyHack"

$logCount = ([regex]::Matches($main, 'console\.(log|info)\(`userData=')).Count
Add-Check ($logCount -eq 1) '启动日志恰好打印一次 userData=' "console.log(userData=...) 出现 $logCount 次"

$legacyProbeLines = New-Object System.Collections.ArrayList
for ($i = 0; $i -lt $mainLines.Length; $i++) {
    if ($mainLines[$i] -match "'studyHack'") { [void]$legacyProbeLines.Add("main.ts:$($i + 1)") }
}
if ($legacyProbeLines.Count -gt 0) {
    Add-Info 'main.ts 旧目录路径字面量（T-040 ①只读探测，非品牌文案）' ($legacyProbeLines -join ', ')
}

Write-Line 'SECTION' '可见文案（setup / web/src）' ''

# ---------------------------------------------------------- 3. 可见文案 -----

$setupHtml = Read-Text -Path $SetupHtmlPath
Add-Check (-not [regex]::IsMatch($setupHtml, 'studyhack', 'IgnoreCase')) 'setup/index.html 不含 studyHack（大小写不敏感）' 'index.html 全文 0 处'
$htmlTitle = [regex]::Match($setupHtml, '(?is)<title>(.*?)</title>').Groups[1].Value.Trim()
Add-Check ($htmlTitle -match 'DubStudio') 'setup/index.html 标题为 DubStudio' "title=$htmlTitle"

$setupJs = Read-Text -Path $SetupJsPath
$setupStrays = @(Get-StrayLegacyLines -Text $setupJs)
$setupEvidence = "stray=$($setupStrays.Count)"
if ($setupStrays.Count -gt 0) { $setupEvidence = $setupEvidence + ' 首处: ' + $setupStrays[0] }
Add-Check ($setupStrays.Count -eq 0) 'setup.js 除冻结标识外无 studyHack' $setupEvidence

$webIndex = Read-Text -Path $WebIndexPath
$webTitle = [regex]::Match($webIndex, '(?is)<title>(.*?)</title>').Groups[1].Value.Trim()
Add-Check ($webTitle -match 'DubStudio') 'web/index.html 标题为 DubStudio' "title=$webTitle"
Add-Check (-not [regex]::IsMatch($webIndex, 'studyhack', 'IgnoreCase')) 'web/index.html 不含 studyHack' 'index.html 全文 0 处'

$srcStrays = New-Object System.Collections.ArrayList
$srcFiles = Get-ChildItem -LiteralPath $WebSrcPath -Recurse -File -Force
$srcScanned = 0
foreach ($file in $srcFiles) {
    if (@('.ts', '.tsx', '.css', '.html') -notcontains $file.Extension) { continue }
    $srcScanned += 1
    $stray = @(Get-StrayLegacyLines -Text (Read-Text -Path $file.FullName))
    if ($stray.Count -gt 0) { [void]$srcStrays.Add("$($file.FullName): $($stray[0])") }
}
$srcEvidence = "扫描 $srcScanned 个文件，stray=$($srcStrays.Count)"
if ($srcStrays.Count -gt 0) { $srcEvidence = $srcEvidence + ' 首处: ' + $srcStrays[0] }
Add-Check ($srcStrays.Count -eq 0) 'web/src 可见文案无 studyHack（仅保留冻结标识）' $srcEvidence

$appTsx = Read-Text -Path (Join-Path $WebSrcPath 'App.tsx')
Add-Check ([regex]::IsMatch($appTsx, 'aria-label="DubStudio')) 'web/src 品牌可访问名 DubStudio' 'App.tsx aria-label="DubStudio 工作台首页"'
$wordmarkOk = [regex]::IsMatch($appTsx, 'className="wordmark">Dub<span className="hack">Studio</span>')
Add-Check $wordmarkOk 'web/src 可见 wordmark 渲染为 DubStudio' 'Dub + Studio 两个 span（hack 仅为样式类名）'

Write-Line 'SECTION' '内部标识零改动计数（web/ 排除 node_modules、dist、release）' ''

# ------------------------------------------------------- 4. 内部标识计数 ----

$identifierPatterns = @('studyhack:', 'studyHackDesktop', 'STUDYHACK_', 'studyhack.last_job_id')
$baseline = @{
    'studyhack:'            = 82
    'studyHackDesktop'      = 48
    'STUDYHACK_'            = 68
    'studyhack.last_job_id' = 3
}
$counts = Get-IdentifierCounts -Root $WebRoot -Patterns $identifierPatterns -ExcludeDirs @('node_modules', 'dist', 'release')
foreach ($pattern in $identifierPatterns) {
    $actual = [int]$counts[$pattern]
    $expected = [int]$baseline[$pattern]
    $label = "标识计数 '$pattern'"
    if ($pattern -eq 'STUDYHACK_') {
        $label = "标识计数 '$pattern'（源内基线；卡内 122 见下条 INFO）"
    }
    Add-Check ($actual -eq $expected) $label "actual=$actual expected=$expected"
}

$releaseResources = Join-Path $UnpackedDir 'resources'
if (Test-Path -LiteralPath $releaseResources) {
    $withRelease = Get-IdentifierCounts -Root $WebRoot -Patterns @('STUDYHACK_') -ExcludeDirs @('node_modules', 'dist')
    $withReleaseValue = [int]$withRelease['STUDYHACK_']
    if ($withReleaseValue -eq 122) {
        Add-Info "STUDYHACK_ 含旧产物口径 = 122" "源 68 + release/win-unpacked/resources 副本 54，与卡内基线 122 一致（旧产物/不计 PASS）"
    } else {
        Add-Info "STUDYHACK_ 含旧产物口径" "actual=$withReleaseValue，与卡内 122 不一致，需按 release 产物现状复核"
    }
} else {
    Add-Info 'STUDYHACK_ 含旧产物口径' 'web/desktop/release/win-unpacked 不存在，无法复现卡内 122 口径；源内基线仍为 68'
}

Write-Line 'SECTION' 'web/package.json 打包名影响（如实报告，不判 FAIL）' ''

# --------------------------------------------------------- 5. package.json ---

if (Test-Path -LiteralPath $PkgPath) {
    $pkg = Get-Content -LiteralPath $PkgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Add-Info 'package.json name' "name=$($pkg.name)（electron-builder 打包名以 productName 为准，name 仅作 asar 元数据/依赖名）"
    $pkgProduct = $pkg.productName
    if ($null -eq $pkgProduct -or $pkgProduct -eq '') {
        Add-Info 'package.json productName' '缺省（未设置）：打包名取 electron-builder.yml 的 productName=DubStudio'
    } else {
        Add-Info 'package.json productName' "productName=$pkgProduct"
    }
    Add-Info 'package.json description' "$($pkg.description)"
} else {
    Add-Info 'package.json' "缺失：$PkgPath"
}

Write-Line 'SECTION' 'release 旧构建产物（旧产物/不计 PASS）' ''

# --------------------------------------------------------- 6. 旧构建产物 ----

if (Test-Path -LiteralPath $UnpackedDir) {
    $exeFiles = @(Get-ChildItem -LiteralPath $UnpackedDir -Filter '*.exe' -File -Force)
    foreach ($exe in $exeFiles) {
        $versionInfo = $exe.VersionInfo
        Add-Info "旧产物 exe VersionInfo" "$($exe.Name): ProductName='$($versionInfo.ProductName)' FileVersion='$($versionInfo.FileVersion)'（旧构建产物/不计 PASS）"
    }
    $asarPath = Join-Path $UnpackedDir 'resources\app.asar'
    if (Test-Path -LiteralPath $asarPath) {
        $asarText = Read-Text -Path $asarPath
        $oldAppId = Count-Literal -Text $asarText -Literal 'com.studyhack.desktop'
        $newAppId = Count-Literal -Text $asarText -Literal 'com.dubstudio.desktop'
        Add-Info '旧产物 app.asar appId' "com.studyhack.desktop=$oldAppId / com.dubstudio.desktop=$newAppId（旧构建产物/不计 PASS）"
    }
} else {
    Add-Info 'release 旧构建产物' 'web/desktop/release/win-unpacked 不存在，跳过'
}
$setupInstallers = @(Get-ChildItem -LiteralPath $ReleaseDir -Filter '*-setup.exe' -File -Force -ErrorAction SilentlyContinue)
foreach ($installer in $setupInstallers) {
    Add-Info 'release 安装器文件' "$($installer.Name)（存在性仅记录；新旧并存安装属 MANUAL）"
}

Write-Line 'SECTION' '未执行 / 人工项' ''

# ---------------------------------------------------------------- 7. MANUAL --

Add-Manual '真实打包启动：日志 userData=<...>\DubStudio 实测' '需运行安装态应用并读取启动日志，本机静态验收不启动打包应用'
Add-Manual '首启生成 %APPDATA%\DubStudio\{settings.json,onboarding.json}' '需真实首启写入用户目录'
Add-Manual '预置旧 %APPDATA%\studyHack\{settings.json,onboarding.json} 不被读取、哈希与存在性不变' '需真实首启 + 旧目录哈希前后对比'
Add-Manual '新旧两版并存：安装/卸载新版后旧安装目录、旧快捷方式、旧 %APPDATA%\studyHack 不变（Lead 人工）' '需真实安装/卸载与文件快照对比'

# ---------------------------------------------------------------- RESULT -----

Write-Host ''
Write-Line 'SUMMARY' 'static checks' "PASS=$passCount FAIL=$failCount INFO=$infoCount MANUAL=$manualCount"
if ($failCount -eq 0) {
    Write-Host "RESULT: PASS ($passCount passed, 0 failed, $infoCount info, $manualCount manual/not-executed)"
    exit 0
}
Write-Host "RESULT: FAIL ($failCount failed, $passCount passed, $infoCount info, $manualCount manual/not-executed)"
foreach ($item in $failures) { Write-Host "  - $item" }
exit 1
