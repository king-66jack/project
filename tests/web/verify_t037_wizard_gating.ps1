#requires -Version 5.1
<#
T-037 wizard-gating acceptance wrapper (verify-only).

HEADLESS BY DESIGN: this script never launches Electron, an installer, a
browser or any GUI window.  It recompiles the desktop TypeScript into
tests/.tmp/t037/ps1 (never into web/desktop/build), executes the real compiled
checksGate/safePath functions through t037_js_probe.cjs, and checks the frozen
source contracts.  Steps that genuinely require a running shell (CDP wizard
interaction, ffmpeg rename, real app.getPath exception dialog, real install)
are printed as MANUAL/INCONCLUSIVE with explicit steps; they are never faked.

Exit codes: 0 headless checks PASS (manual items still pending), 1 FAIL, 2 BLOCKED.
#>
param()

$ErrorActionPreference = 'Stop'
$oldConsoleEncoding = [Console]::OutputEncoding
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$OutputEncoding = New-Object Text.UTF8Encoding($false)

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Tmp = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t037\ps1'
$Probe = Join-Path $PSScriptRoot 't037_js_probe.cjs'
$Tsc = Join-Path $Repo 'web\node_modules\typescript\lib\tsc.js'
$TsConfig = Join-Path $Repo 'web\desktop\tsconfig.json'
$Src = Join-Path $Repo 'web\desktop\src'
$Setup = Join-Path $Repo 'web\desktop\setup'
$failures = New-Object System.Collections.ArrayList

function Log([string]$message) { Write-Host $message }
function Fail([string]$message) { [void]$failures.Add($message); Log ('FAIL: ' + $message) }
function Blocked([string]$message) { Log ('BLOCKED: ' + $message); exit 2 }
function Check([bool]$condition, [string]$message) {
    if ($condition) { Log ('PASS: ' + $message) } else { Fail $message }
}

try {
    $node = Get-Command node -ErrorAction SilentlyContinue
    if (-not $node -or -not (Test-Path -LiteralPath $Tsc)) { Blocked 'node / typescript tsc unavailable' }
    New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $buildLog = & node $Tsc -p $TsConfig --outDir $Tmp --sourceMap false 2>&1
    if ($LASTEXITCODE -ne 0) { Blocked ('tsc failed: ' + ($buildLog -join ' ')) }
    $mainJs = Join-Path $Tmp 'main.js'

    function Invoke-Probe([hashtable]$request) {
        $request['buildDir'] = $Tmp
        $json = $request | ConvertTo-Json -Depth 12 -Compress
        $output = $json | & node $Probe
        if ($LASTEXITCODE -ne 0) { throw ('probe failed: ' + ($output -join ' ')) }
        return ($output -join '') | ConvertFrom-Json
    }

    # --- contract 1: classification lives in main only ---------------------
    $mainText = Get-Content -LiteralPath (Join-Path $Src 'main.ts') -Raw -Encoding UTF8
    $setupText = Get-Content -LiteralPath (Join-Path $Setup 'setup.js') -Raw -Encoding UTF8
    Check ($mainText.Contains("const INSTALLABLE_CHECK_IDS = ['python_runtime', 'model_asr', 'model_tts']")) 'main holds installable class truth'
    Check ($setupText.Contains('wizard.checksGate') -and -not $setupText.Contains('INSTALLABLE_CHECK_IDS')) 'setup.js renders gate without re-classifying'
    Check ($setupText.Contains("'重试安装'") -and $setupText.Contains("'返回第②步按提示修复'")) 'step-3 retry labels present'

    # --- contract 1: real compiled gate, synthetic reports ----------------
    $cases = @(
        @{ name = 'installable_fail'; state = 'done'; report = @{ ok = $false; items = @(@{ id = 'python_runtime'; label = 'runtime'; status = 'FAIL'; required = $true; installable = $true }) } },
        @{ name = 'non_installable_fail'; state = 'done'; report = @{ ok = $false; items = @(@{ id = 'ffmpeg'; label = 'ffmpeg'; status = 'FAIL'; required = $true; installable = $false }) } },
        @{ name = 'installable_unknown'; state = 'done'; report = @{ ok = $false; items = @(@{ id = 'model_asr'; label = 'asr'; status = 'UNKNOWN'; required = $true; installable = $true }) } },
        @{ name = 'vram_warn'; state = 'done'; report = @{ ok = $true; items = @(@{ id = 'vram'; label = 'vram'; status = 'WARN'; required = $true; installable = $false }) } }
    )
    $gate = Invoke-Probe @{ action = 'gate'; cases = $cases }
    $byName = @{}
    foreach ($entry in $gate.cases) { $byName[$entry.name] = $entry }
    Check ($byName['installable_fail'].gate.canAdvanceToInstall -eq $true) 'installable FAIL advances to step 3'
    Check ($byName['installable_fail'].gate.nextLabel -eq '下一步 · 安装所需组件') 'installable FAIL label'
    Check ($byName['installable_fail'].ok -eq $false) 'advancing never flips ok to PASS'
    Check ($byName['non_installable_fail'].gate.canAdvanceToInstall -eq $false) 'non-installable FAIL blocks'
    Check ($byName['installable_unknown'].gate.canAdvanceToInstall -eq $false) 'UNKNOWN still blocks'
    Check ($byName['vram_warn'].gate.canAdvanceToInstall -eq $true) 'WARN never blocks'

    # --- contract 2/4/5: recheck, single source, appData fallback ----------
    Check ($mainText.Contains('const report = await collectChecks();') -and $mainText.Contains("wizardStep = 'install'")) 'auto recheck stays on step 3'
    Check ($mainText.Contains("'--runtime-root', requireRuntimeRoot()") -and $mainText.Contains('STUDYHACK_RUNTIME_ROOT: runtimeRoot.value')) 'four consumers share resolved root'
    Check ($mainText.Contains('await reportStartupPathIssue();')) 'appData dialog deferred until ready'
    $appData = Invoke-Probe @{ action = 'appdata'; throwNames = @('appData'); paths = @{ home = 'C:/Users/tester'; appData = 'C:/broken' }; env = @{ USERPROFILE = 'C:/Users/tester' } }
    Check ($appData.value.appData -eq 'C:\Users\tester\.dubstudio') 'appData fallback is <home>\.dubstudio'

    # --- frozen channels ---------------------------------------------------
    $protocolText = Get-Content -LiteralPath (Join-Path $Src 'protocol.ts') -Raw -Encoding UTF8
    Check ($protocolText.Contains("studyhack:setup:runtime-directory")) 'new runtime-directory channel present'
    Check ($protocolText.Contains('chooseRuntimeDirectory(): Promise<string | null>') -and $protocolText.Contains('useRuntimeDirectory(directory: string, accepted: boolean): Promise<SetupSnapshot>')) 'new bridge methods present'
    Check (([regex]::Matches($protocolText, 'studyhack:setup:runtime-directory')).Count -eq 1) 'only one runtime-directory channel'

    # --- manual steps (never automated here) ------------------------------
    Log ''
    Log 'INCONCLUSIVE (MANUAL, Lead-owned) - no GUI was started by this script:'
    Log '  a. Real shell @ step 2 with empty runtime + empty models -> "下一步 · 安装所需组件" enabled, can enter step 3.'
    Log '  b. Rename ffmpeg.exe -> ffmpeg.exe.off -> step 2 next disabled with repair hint; restore -> enabled.'
    Log '  c. Force self-check timeout/UNKNOWN -> next stays disabled.'
    Log '  d. Mid-band vram WARN -> no block.'
    Log '  e. Dry-run install -> auto recheck: all green -> step 4 + onboarding; models still missing -> stay on step 3, notice lists remaining, retry visible, no skip, no onboarding, no sidecar.'
    Log '  f. Real app.getPath("appData") exception -> deferred dialog; appData falls back to <home>\.dubstudio.'
    Log '  g. Real machine: set runtime dir to D:, run 2->3 reinstall (26G models, GPU), verify old C: runtime not deleted.'

    if ($failures.Count -gt 0) {
        Log ('RESULT: FAIL (' + $failures.Count + ' headless checks failed)')
        exit 1
    }
    Log 'RESULT: PASS (headless); manual items above remain INCONCLUSIVE'
    exit 0
}
catch {
    Log ('BLOCKED: ' + $_.Exception.Message)
    exit 2
}
finally {
    [Console]::OutputEncoding = $oldConsoleEncoding
}
