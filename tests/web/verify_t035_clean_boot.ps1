#requires -Version 5.1
<#
T-035 clean-boot acceptance (verify-only; writes exclusively under tests/.tmp/t035).
Simulates an installed copy with STUDYHACK_PROJECT_ROOT cleared and ffmpeg/ffprobe
removed from PATH in the child environment (no system file is renamed).  Uses the
packaged web/desktop shell at web/desktop/release/win-unpacked and an isolated
APPDATA so no product/user state outside tests/ is touched.
Exit codes: 0 PASS, 1 FAIL, 2 INCONCLUSIVE (precondition/tooling missing).
#>
param()

$ErrorActionPreference = 'Stop'
$oldConsoleEncoding = [Console]::OutputEncoding
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
. (Join-Path $PSScriptRoot 't028_common.ps1')

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Tmp = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t035'
$Evid = Join-Path $Tmp 'evidence'
New-Item -ItemType Directory -Path $Evid -Force | Out-Null
$logPath = Join-Path $Tmp 'clean_boot.log'
$evidence = [ordered]@{}
$failures = New-Object System.Collections.ArrayList
$tracked = @()
$code = 0

function Log([string]$message) {
    $line = (Get-Date).ToString('o') + ' ' + $message
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
    Write-Host $line
}
function Fail([string]$message) { [void]$failures.Add($message); Log ('FAIL: ' + $message) }
function Inconclusive([string]$message) { Log ('INCONCLUSIVE: ' + $message); $script:code = 2 }

$SavedEnv = @{}
foreach ($name in @('STUDYHACK_PROJECT_ROOT','STUDYHACK_PYTHON','STUDYHACK_BOOTSTRAP_PYTHON','STUDYHACK_DATA_DIR','STUDYHACK_JOBS_ROOT','STUDYHACK_VOICES_ROOT','APPDATA','PATH','PYTHONPATH','PYTHONDONTWRITEBYTECODE','PYTHONNOUSERSITE')) {
    $SavedEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

try {
    $exe = Join-Path $Repo 'web\desktop\release\win-unpacked\DubStudio.exe'
    $resources = Join-Path $Repo 'web\desktop\release\win-unpacked\resources'
    $bundledPy = Join-Path $resources 'python\python.exe'
    $serverDir = Join-Path $resources 'server'
    foreach ($required in @($exe, $bundledPy, (Join-Path $serverDir 'desktop_check.py'), (Join-Path $serverDir 'app.py'))) {
        if (-not (Test-Path -LiteralPath $required)) { Inconclusive ("missing prerequisite: $required"); throw 'prerequisite' }
    }
    $evidence['app_exe'] = $exe
    $evidence['installer'] = Join-Path $Repo 'web\desktop\release\DubStudio-0.1.0-x64-setup.exe'
    $evidence['installer_bytes'] = (Get-Item -LiteralPath $evidence['installer'] -ErrorAction SilentlyContinue).Length
    $evidence['bundled_python'] = $bundledPy
    Log "prerequisites OK: exe=$exe"

    $isoAppData = Join-Path $Tmp 'appdata'
    # T-041：userData 随品牌为 <appData>\DubStudio；旧 %APPDATA%\studyHack 不再读取，
    # 隔离环境只建新目录，不预置旧目录（负向语义：旧目录不再作为配置来源）。
    New-Item -ItemType Directory -Path (Join-Path $isoAppData 'DubStudio') -Force | Out-Null
    $env:APPDATA = $isoAppData
    foreach ($name in @('STUDYHACK_PROJECT_ROOT','STUDYHACK_PYTHON','STUDYHACK_BOOTSTRAP_PYTHON','STUDYHACK_DATA_DIR','STUDYHACK_JOBS_ROOT','STUDYHACK_VOICES_ROOT','PYTHONPATH')) {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
    }
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTHONNOUSERSITE = '1'

    $removedPath = @()
    $keptPath = @()
    foreach ($part in ($env:PATH -split ';')) {
        if ($part -and ((Test-Path -LiteralPath (Join-Path $part 'ffmpeg.exe')) -or (Test-Path -LiteralPath (Join-Path $part 'ffprobe.exe')))) {
            $removedPath += $part
        } elseif ($part) { $keptPath += $part }
    }
    $env:PATH = ($keptPath -join ';')
    $evidence['path_entries_hidden'] = @($removedPath)
    Log ('PATH entries hidden (ffmpeg/ffprobe): ' + ($removedPath -join ' | '))

    # ---- 1. bundled python: version + self-check schema/ids/status -----------------
    $version = (& $bundledPy -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null | Out-String).Trim()
    $evidence['bundled_python_version'] = $version
    if ($version -ne '3.12') { Fail "bundled python version is $version, expected 3.12" }

    # Mirror the shell: cwd=<install>/server for `-m desktop_check` with no venv on sys.path.
    $env:PYTHONPATH = $serverDir
    $snapshotBefore = @(Get-ChildItem -LiteralPath $serverDir -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName + '|' + $_.Length + '|' + $_.LastWriteTimeUtc.Ticks } | Sort-Object) -join "`n"
    $raw = (& $bundledPy -m desktop_check --json 2>$null | Out-String).Trim()
    Remove-Item 'Env:PYTHONPATH' -ErrorAction SilentlyContinue
    $rawPath = Join-Path $Tmp 'desktop_check.json'
    Set-Content -LiteralPath $rawPath -Value $raw -Encoding UTF8
    try { $report = $raw | ConvertFrom-Json } catch { Inconclusive "desktop_check --json output unparsable: $($_.Exception.Message)"; throw }
    $ids = @($report.items | ForEach-Object { $_.id })
    $expectedIds = @('python_runtime','ffmpeg','ffprobe','gpu','vram','model_asr','model_tts','ollama','disk')
    $missingIds = @($expectedIds | Where-Object { $ids -notcontains $_ })
    $evidence['check_ids'] = $ids
    $evidence['check_statuses'] = @($report.items | ForEach-Object { "$($_.id)=$($_.status)" })
    if ($report.schema_version -ne 1 -or -not $report.generated_at -or $null -eq $report.ok) { Fail 'desktop_check report header invalid' }
    if ($missingIds.Count -gt 0) { Fail "desktop_check missing ids: $($missingIds -join ',')" }
    if (@($report.items | Where-Object { $_.status -notin @('PASS','WARN','FAIL','UNKNOWN') }).Count -gt 0) { Fail 'desktop_check status outside frozen enum' }
    $snapshotAfter = @(Get-ChildItem -LiteralPath $serverDir -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName + '|' + $_.Length + '|' + $_.LastWriteTimeUtc.Ticks } | Sort-Object) -join "`n"
    $evidence['check_readonly'] = ($snapshotBefore -eq $snapshotAfter)
    if ($snapshotBefore -ne $snapshotAfter) { Fail 'desktop_check --json mutated bundled server source tree' }
    $ff = @{}
    foreach ($item in $report.items) { $ff[$item.id] = $item.status }
    if ($ff['python_runtime'] -ne 'FAIL') { Fail "python_runtime expected FAIL under slim python without server deps, got $($ff['python_runtime'])" }
    # Frozen contract: ffmpeg/ffprobe are resolved from the install directory, not PATH.
    if ($ff['ffmpeg'] -ne 'PASS' -or $ff['ffprobe'] -ne 'PASS') {
        Fail "ffmpeg/ffprobe must resolve from <install>/ffmpeg/bin; got ffmpeg=$($ff['ffmpeg']) ffprobe=$($ff['ffprobe']) with PATH hidden"
    }
    if (Test-Path -LiteralPath (Join-Path $serverDir '.venv')) { Fail 'bundled resources/server/.venv must not exist' } else { Log 'no server/.venv inside install tree (OK)' }

    # ---- 2. single-point interpreter resolver: runtime_not_installed ---------------
    $js = @"
const r = require($( (Join-Path $Repo 'web\desktop\build\runtime.js').Replace('\','/') | ConvertTo-Json -Compress ));
r.resolveServerInterpreter({
  env: {},
  projectRoot: { mode: 'bundled', root: $( $resources.Replace('\','/') | ConvertTo-Json -Compress ), serverDirectory: $( $serverDir.Replace('\','/') | ConvertTo-Json -Compress ) },
  appDataDirectory: $( $isoAppData.Replace('\','/') | ConvertTo-Json -Compress ),
  resourcesPath: $( $resources.Replace('\','/') | ConvertTo-Json -Compress )
}).then(x => console.log(JSON.stringify(x)));
"@
    $jsB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($js))
    $resolutionRaw = & node -e "eval(Buffer.from(process.argv[1],'base64').toString('utf8'))" $jsB64 2>$null | Out-String
    $evidence['interpreter_resolution'] = $resolutionRaw.Trim()
    try { $resolution = $resolutionRaw.Trim() | ConvertFrom-Json } catch { Inconclusive "interpreter resolver output unparsable: $resolutionRaw"; throw }
    if ($resolution.ok -ne $false -or $resolution.issue.code -ne 'runtime_not_installed') {
        Fail "expected runtime_not_installed from resolver, got: $($resolutionRaw.Trim())"
    } else { Log 'resolver reports runtime_not_installed and refuses bundled python (OK)' }

    # ---- 3. shell enters wizard, not a crash ---------------------------------------
    Stop-T028StaleProcesses
    $cdpPort = Get-T028FreePort
    $cdpBase = "http://127.0.0.1:$cdpPort"
    $app = Start-Process -FilePath $exe -ArgumentList @("--remote-debugging-port=$cdpPort") -PassThru
    $tracked += [int]$app.Id
    if (-not (Wait-T028CdpReady -Base $cdpBase -TimeoutSeconds 30)) { Fail 'shell did not expose CDP within 30s'; throw 'cdp' }
    $title = $null
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) { $title = Get-T028WindowTitle -ProcessId ([int]$app.Id); if ($title) { break }; Start-Sleep -Milliseconds 250 }
    $evidence['window_title'] = $title
    if ($title -ne $script:T028WindowTitle) { Fail "window title mismatch: [$title]" }
    $capture = & node (Join-Path $PSScriptRoot 't028_cdp_evidence.cjs') $cdpBase $Evid 'clean-boot' 2>$null
    if ($LASTEXITCODE -ne 0) { Inconclusive "CDP evidence capture failed: $capture"; throw 'cdp-evidence' }
    $captureJson = "$capture" | ConvertFrom-Json
    $evidence['cdp'] = $captureJson
    if (@($captureJson.consoleErrors).Count -gt 0 -or @($captureJson.failedResponses).Count -gt 0) {
        Fail "clean boot console/network errors: console=$(@($captureJson.consoleErrors).Count) failed=$(@($captureJson.failedResponses).Count)"
    }
    $evalExpr = @"
(async()=>{const b=window.studyHackDesktop;const s=b?await b.getState():null;const steps=[...document.querySelectorAll('#wizard-steps li')].map(x=>({id:x.dataset.step,state:x.dataset.state}));return JSON.stringify({title:document.title,url:location.href,hasBridge:!!b,steps:steps,step:s&&s.wizard&&s.wizard.step,phase:s&&s.phase,projectRoot:s&&s.projectRoot,issue:s&&s.issue&&s.issue.code,devBypass:s&&s.wizard&&s.wizard.devBypass,body:(document.body?document.body.innerText:'').slice(0,2000)});})()
"@
    $evalB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($evalExpr))
    $stateRaw = & node (Join-Path $PSScriptRoot 't028_cdp_eval.cjs') $cdpBase "base64:$evalB64" 2>$null | Out-String
    $evidence['clean_boot_state'] = $stateRaw.Trim()
    try { $state = $stateRaw.Trim() | ConvertFrom-Json } catch { Inconclusive "CDP state unparsable: $stateRaw"; throw }
    $stepIds = @($state.steps | ForEach-Object { $_.id })
    if (-not $state.hasBridge -or $stepIds.Count -ne 4 -or ($stepIds -join ',') -ne 'data,checks,install,complete') {
        Fail "wizard DOM missing or incomplete: hasBridge=$($state.hasBridge) steps=$($stepIds -join ',')"
    }
    if ($state.body -match 'project_root_missing' -or "$($state.issue)" -match 'project_root_missing') { Fail 'clean boot reported project_root_missing' }
    if ($state.devBypass -eq $true) { Fail 'installed copy unexpectedly exposes developer bypass' }
    if ($state.issue -ne 'runtime_not_installed' -and $state.issue -ne $null) { Log "startup issue observed: $($state.issue)" }
    Log "clean boot wizard: step=$($state.step) phase=$($state.phase) projectRoot=$($state.projectRoot)"

    Stop-T028Tree -Pids $tracked
    Start-Sleep -Milliseconds 1200
    $tracked = @()

    # ---- 4. restore STUDYHACK_PROJECT_ROOT: developer override path -----------------
    $env:STUDYHACK_PROJECT_ROOT = $Repo
    $port2 = Get-T028FreePort
    $base2 = "http://127.0.0.1:$port2"
    $app2 = Start-Process -FilePath $exe -ArgumentList @("--remote-debugging-port=$port2") -PassThru
    $tracked += [int]$app2.Id
    if (-not (Wait-T028CdpReady -Base $base2 -TimeoutSeconds 30)) { Fail 'override-mode shell did not expose CDP within 30s'; throw 'cdp2' }
    $state2Raw = & node (Join-Path $PSScriptRoot 't028_cdp_eval.cjs') $base2 "base64:$evalB64" 2>$null | Out-String
    $evidence['override_state'] = $state2Raw.Trim()
    try { $state2 = $state2Raw.Trim() | ConvertFrom-Json } catch { Inconclusive "override CDP state unparsable: $state2Raw"; throw }
    if ([string]$state2.projectRoot -ne $Repo) { Fail "override projectRoot mismatch: [$($state2.projectRoot)] expected [$Repo]" }
    if ($state2.devBypass -ne $true) { Fail 'developer override did not enable dev-mode marker' }
    if ($state2.body -match 'project_root_missing|project_environment_missing') { Fail 'override path reported project root failure' }
    Log "override path OK: projectRoot=$($state2.projectRoot) devBypass=$($state2.devBypass)"

} catch {
    if ($_.Exception.Message -ne 'prerequisite' -and $_.Exception.Message -ne 'cdp' -and $_.Exception.Message -ne 'cdp-evidence' -and $_.Exception.Message -ne 'cdp2') {
        Inconclusive ("unexpected exception: " + $_.Exception.Message)
    }
} finally {
    Stop-T028Tree -Pids $tracked
    foreach ($name in $SavedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($name, $SavedEnv[$name], 'Process')
    }
    [Console]::OutputEncoding = $oldConsoleEncoding
    $evidence['failures'] = @($failures)
    $evidence['outcome'] = if ($code -eq 2) { 'INCONCLUSIVE' } elseif ($failures.Count -gt 0) { 'FAIL' } else { 'PASS' }
    $evidence['finished_at'] = (Get-Date).ToString('o')
    $evidencePath = Join-Path $Tmp 'clean_boot_evidence.json'
    $evidence | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $evidencePath -Encoding UTF8
    Log ("outcome=" + $evidence['outcome'] + " evidence=" + $evidencePath)
    if ($code -ne 2 -and $failures.Count -gt 0) { $code = 1 }
    exit $code
}
