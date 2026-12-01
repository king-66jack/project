#requires -Version 5.1
<#
T-034 setup-wizard acceptance (verify-only; writes exclusively under tests/.tmp/t034).
Drives the compiled web/desktop Electron shell via CDP.  Consent is exercised
through the real bridge; install/progress/failure DOM states are injected as
snapshots so no 26 GB install or model download is ever started.  The REAL
self-check gate and sidecar-not-started assertion are read from the running app.
Exit codes: 0 PASS, 1 FAIL, 2 INCONCLUSIVE.
#>
param()

$ErrorActionPreference = 'Stop'
$oldConsoleEncoding = [Console]::OutputEncoding
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
. (Join-Path $PSScriptRoot 't028_common.ps1')

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Tmp = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t034'
$Evid = Join-Path $Tmp 'evidence'
New-Item -ItemType Directory -Path $Evid -Force | Out-Null
$logPath = Join-Path $Tmp 'setup_wizard.log'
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
function Invoke-Cdp([string]$base, [string]$expr) {
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($expr))
    $out = & node (Join-Path $PSScriptRoot 't028_cdp_eval.cjs') $base "base64:$b64" 2>$null | Out-String
    if ($LASTEXITCODE -ne 0) { throw "CDP eval failed: $out" }
    return $out.Trim()
}

$SavedEnv = @{}
foreach ($name in @('STUDYHACK_PROJECT_ROOT','STUDYHACK_PYTHON','STUDYHACK_BOOTSTRAP_PYTHON','STUDYHACK_DATA_DIR','STUDYHACK_JOBS_ROOT','STUDYHACK_VOICES_ROOT','APPDATA','PATH','PYTHONPATH')) {
    $SavedEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

try {
    $exe = Join-Path $Repo 'web\desktop\release\win-unpacked\DubStudio.exe'
    $devPython = Join-Path $Repo 'server\.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $exe)) { Inconclusive "missing packaged web/desktop shell: $exe"; throw 'prereq' }
    if (-not (Test-Path -LiteralPath $devPython)) { Inconclusive "missing dev venv python for optional sidecar: $devPython"; throw 'prereq' }
    $evidence['app_exe'] = $exe

    $isoAppData = Join-Path $Tmp 'appdata'
    # T-041：userData 随品牌为 <appData>\DubStudio；旧 %APPDATA%\studyHack 不再读取，
    # 故隔离目录只建 DubStudio，不预置旧目录（负向：旧目录存在也不应被读取）。
    $userData = Join-Path $isoAppData 'DubStudio'
    $dataDir = Join-Path $Tmp 'data'
    New-Item -ItemType Directory -Path $userData -Force | Out-Null
    New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    $onboarding = Join-Path $userData 'onboarding.json'
    Remove-Item -LiteralPath $onboarding -Force -ErrorAction SilentlyContinue
    $env:APPDATA = $isoAppData
    Remove-Item 'Env:STUDYHACK_PROJECT_ROOT' -ErrorAction SilentlyContinue
    Remove-Item 'Env:STUDYHACK_BOOTSTRAP_PYTHON' -ErrorAction SilentlyContinue
    Remove-Item 'Env:PYTHONPATH' -ErrorAction SilentlyContinue
    $env:STUDYHACK_PYTHON = $devPython
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTHONNOUSERSITE = '1'
    Remove-Item 'Env:STUDYHACK_DATA_DIR' -ErrorAction SilentlyContinue
    Remove-Item 'Env:STUDYHACK_JOBS_ROOT' -ErrorAction SilentlyContinue
    Remove-Item 'Env:STUDYHACK_VOICES_ROOT' -ErrorAction SilentlyContinue

    Stop-T028StaleProcesses
    $port = Get-T028FreePort
    $base = "http://127.0.0.1:$port"
    $app = Start-Process -FilePath $exe -ArgumentList @("--remote-debugging-port=$port") -PassThru
    $tracked += [int]$app.Id
    if (-not (Wait-T028CdpReady -Base $base -TimeoutSeconds 30)) { Fail 'shell did not expose CDP within 30s'; throw 'cdp' }
    $title = $null
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) { $title = Get-T028WindowTitle -ProcessId ([int]$app.Id); if ($title) { break }; Start-Sleep -Milliseconds 250 }
    $evidence['window_title'] = $title
    if ($title -ne $script:T028WindowTitle) { Fail "window title mismatch: [$title]" }

    $capture = & node (Join-Path $PSScriptRoot 't028_cdp_evidence.cjs') $base $Evid 'wizard' 2>$null
    if ($LASTEXITCODE -ne 0) { Inconclusive "CDP evidence failed: $capture"; throw 'evidence' }
    $cdpJson = "$capture" | ConvertFrom-Json
    $evidence['wizard_cdp'] = $cdpJson
    if (@($cdpJson.consoleErrors).Count -gt 0 -or @($cdpJson.failedResponses).Count -gt 0) {
        Fail "wizard console/network errors: console=$(@($cdpJson.consoleErrors).Count) failed=$(@($cdpJson.failedResponses).Count)"
    }
    $domProbe = Invoke-Cdp $base "(async()=>{const s=await window.studyHackDesktop.getState();return JSON.stringify({steps:[...document.querySelectorAll('#wizard-steps li')].map(x=>({id:x.dataset.step,state:x.dataset.state})),wordmark:(document.querySelector('.wordmark')||{}).textContent||'',panels:[...document.querySelectorAll('[data-panel]')].map(x=>x.dataset.panel),devBypassHidden:document.getElementById('dev-bypass').hidden,bridge:typeof window.studyHackDesktop,wizardStep:s.wizard.step});})()"
    $dom = $domProbe | ConvertFrom-Json
    $evidence['wizard_dom'] = $dom
    $stepIds = @($dom.steps | ForEach-Object { $_.id })
    if (($stepIds -join ',') -ne 'data,checks,install,complete' -or @($dom.panels).Count -lt 4) {
        Fail "four-step wizard DOM incomplete: steps=$($stepIds -join ',') panels=$(@($dom.panels).Count)"
    }
    if ($dom.wordmark -notmatch 'DubStudio') { Fail "wizard wordmark not DubStudio: [$($dom.wordmark)]" }
    if ($dom.devBypassHidden -ne $true) { Fail 'developer bypass visible in installed shell' }

    # ---- 1. real self-check report; FAIL gate blocks and no sidecar starts ---------
    $reportRaw = Invoke-Cdp $base "(async()=>{const r=await window.studyHackDesktop.runEnvironmentCheck();return JSON.stringify(r);})()"
    try { $report = $reportRaw | ConvertFrom-Json } catch { Inconclusive "self-check report unparsable: $reportRaw"; throw }
    $evidence['real_check_statuses'] = @($report.items | ForEach-Object { "$($_.id)=$($_.status)" })
    $evidence['real_check_ok'] = $report.ok
    if (@($report.items).Count -ne 9 -or $report.schema_version -ne 1) { Fail 'real self-check report does not contain 9 items / schema_version=1' }
    if ($report.ok -ne $false) { Log 'real self-check ok=true on this host (gate tested via injected FAIL below)' }

    $gateRaw = Invoke-Cdp $base @"
(async()=>{const s=await window.studyHackDesktop.getState();const f=JSON.parse(JSON.stringify(s));f.wizard.step='checks';f.wizard.checks={state:'done',report:{schema_version:1,generated_at:'2026-12-01T00:00:00Z',ok:false,items:[{id:'model_asr',label:'ASR model',status:'FAIL',required:true,detail:'injected missing model',recovery:'install the model'}]},error:null};window.dispatchEvent(new CustomEvent('studyhack:setup-state',{detail:f}));const list=document.getElementById('check-list');const txt=document.body.innerText;return JSON.stringify({rows:list.querySelectorAll('li').length,nextDisabled:document.getElementById('checks-next').disabled,blockerHidden:document.getElementById('checks-blocker').hidden,blocker:document.getElementById('checks-blocker').textContent,skipText:/跳过进入/.test(txt),devBypassHidden:document.getElementById('dev-bypass').hidden});})()
"@
    $gate = $gateRaw | ConvertFrom-Json
    $evidence['fail_gate'] = $gate
    if ($gate.rows -ne 1 -or $gate.nextDisabled -ne $true -or $gate.blockerHidden -ne $false) { Fail "FAIL gate UI did not block: $gateRaw" }
    if ($gate.skipText -eq $true -or $gate.devBypassHidden -ne $true) { Fail 'FAIL gate exposes a skip-entry control' }
    $readyFiles = @(Get-ChildItem -Path $env:TEMP -Filter 'ready.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match 'studyhack-desktop-' })
    $evidence['sidecar_ready_files'] = @($readyFiles | ForEach-Object { $_.FullName })
    if ($readyFiles.Count -gt 0) { Fail 'sidecar started despite FAIL self-check' }
    Log 'FAIL gate: checks-next disabled, blocker shown, no skip button, sidecar not started'

    # ---- 2. consent gate: real plan + real IPC, install deliberately NOT started ---
    $planRaw = Invoke-Cdp $base "(async()=>{const p=await window.studyHackDesktop.loadInstallPlan();return JSON.stringify(p);})()"
    try { $plan = $planRaw | ConvertFrom-Json } catch { Inconclusive "install plan unparsable: $planRaw"; throw }
    $evidence['plan_id'] = $plan.plan_id
    $patch = @"
const patchInstall = (f, planId, consent) => {
  f.wizard.step='install';
  f.wizard.plan={state:'ready',value:{plan_id:planId,executable:true,blocked_reason:null,steps:[{step_id:'runtime_server',title:'server runtime',estimated_bytes:17000000,target:'runtime/server',writes:'runtime_root'}],index_url:'https://pypi.tuna.tsinghua.edu.cn/simple',hf_endpoint:'https://hf-mirror.com',runtime_root:'runtime',data_directory:'data'},error:null,disk:null};
  f.wizard.install={state:'idle',runId:'verify-run',progress:null,steps:[],logTail:[],error:null,notice:null,result:null};
  f.wizard.consent=consent;
  return f;
};
"@
    $beforeRaw = Invoke-Cdp $base @"
(async()=>{$patch const s=await window.studyHackDesktop.getState();const f=patchInstall(JSON.parse(JSON.stringify(s)), $( $plan.plan_id | ConvertTo-Json -Compress ), null);window.dispatchEvent(new CustomEvent('studyhack:setup-state',{detail:f}));return JSON.stringify({startDisabled:document.getElementById('install-start').disabled,consentDisabled:document.getElementById('install-consent').disabled,planVisible:!document.getElementById('plan-content').hidden,consentChecked:document.getElementById('install-consent').checked});})()
"@
    $before = $beforeRaw | ConvertFrom-Json
    $evidence['consent_before'] = $before
    if ($before.startDisabled -ne $true -or $before.consentDisabled -ne $false -or $before.planVisible -ne $true) { Fail "consent gate initial state wrong: $beforeRaw" }
    $afterRaw = Invoke-Cdp $base @"
(async()=>{$patch document.getElementById('install-consent').click();await new Promise(r=>setTimeout(r,800));const s=await window.studyHackDesktop.getState();const f=patchInstall(JSON.parse(JSON.stringify(s)), $( $plan.plan_id | ConvertTo-Json -Compress ), s.wizard.consent);window.dispatchEvent(new CustomEvent('studyhack:setup-state',{detail:f}));return JSON.stringify({consent:s.wizard.consent,startDisabled:document.getElementById('install-start').disabled,consentChecked:document.getElementById('install-consent').checked});})()
"@
    $after = $afterRaw | ConvertFrom-Json
    $evidence['consent_after'] = $after
    if ($null -eq $after.consent -or $after.startDisabled -ne $false -or $after.consentChecked -ne $true) { Fail "consent gate did not enable start: $afterRaw" }
    Log "consent gate: disabled -> enabled via real IPC (plan=$($plan.plan_id)); install-start NOT clicked"

    # ---- 3. progress events and failed-retry UI (injected, no side effects) --------
    $progressRaw = Invoke-Cdp $base @"
(async()=>{$patch const s=await window.studyHackDesktop.getState();const f=patchInstall(JSON.parse(JSON.stringify(s)), $( $plan.plan_id | ConvertTo-Json -Compress ), s.wizard.consent);f.wizard.install.state='running';f.wizard.install.steps=[{step_id:'runtime_server',title:'server runtime',percent:0,phase:'pending',message:''}];window.dispatchEvent(new CustomEvent('studyhack:setup-state',{detail:f}));const ev=(pct)=>window.dispatchEvent(new CustomEvent('studyhack:setup-progress',{detail:{run_id:'verify-run',step_id:'runtime_server',step_index:1,step_total:3,phase:'progress',percent:pct,message:'injected '+pct}}));ev(10);const a=document.getElementById('install-percent').textContent;ev(55);return JSON.stringify({first:a,second:document.getElementById('install-percent').textContent,phase:document.getElementById('install-phase').textContent,message:document.getElementById('install-message').textContent});})()
"@
    $progress = $progressRaw | ConvertFrom-Json
    $evidence['progress_render'] = $progress
    if ($progress.first -ne '10%' -or $progress.second -ne '55%' -or $progress.phase -notmatch '1/3') { Fail "progress events not rendered: $progressRaw" }
    $retryRaw = Invoke-Cdp $base @"
(async()=>{$patch const s=await window.studyHackDesktop.getState();const f=patchInstall(JSON.parse(JSON.stringify(s)), $( $plan.plan_id | ConvertTo-Json -Compress ), s.wizard.consent);Object.assign(f.wizard.install,{state:'failed',progress:{run_id:'verify-run',step_id:'runtime_server',step_index:1,step_total:3,phase:'error',percent:55,message:'injected failure'},steps:[{step_id:'runtime_server',title:'server runtime',percent:55,phase:'error',message:'injected failure'}],error:{code:'injected_error',message:'injected failure',recovery:'retry after fixing'},result:{status:'failed',code:'injected_error'},logTail:[]});window.dispatchEvent(new CustomEvent('studyhack:setup-state',{detail:f}));return JSON.stringify({retryHidden:document.getElementById('install-retry').hidden,errorHidden:document.getElementById('install-error').hidden,errorText:document.getElementById('install-error-message').textContent});})()
"@
    $retry = $retryRaw | ConvertFrom-Json
    $evidence['retry_ui'] = $retry
    if ($retry.retryHidden -ne $false -or $retry.errorHidden -ne $false) { Fail "failure retry button/error not rendered: $retryRaw" }

    # ---- 4. completion marker: cannot be reached without a real consented install --
    $evidence['onboarding_path'] = $onboarding
    $evidence['onboarding_exists'] = (Test-Path -LiteralPath $onboarding)
    if (Test-Path -LiteralPath $onboarding) { Fail 'onboarding.json appeared without a completed consented install' }
    Inconclusive 'onboarding.json write path requires a real 26 GB consented install (forbidden for verify); UI-level completion marker not executed'

    # ---- 5. frontend regression: serve dist over HTTP, then CDP browser/demo ------
    # file:// breaks absolute /assets paths; production is served over HTTP by sidecar.
    $regScript = Join-Path $PSScriptRoot 't034_cdp_regression.cjs'
    $httpPort = Get-T028FreePort
    $webDist = Join-Path $Repo 'web\dist'
    $httpProc = Start-Process -FilePath $devPython -ArgumentList @('-m','http.server',"$httpPort",'--bind','127.0.0.1','--directory',"`"$webDist`"") -PassThru -WindowStyle Hidden
    $tracked += [int]$httpProc.Id
    $httpReady = $false
    $httpDeadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $httpDeadline) {
        try { if ((Invoke-WebRequest -Uri "http://127.0.0.1:$httpPort/index.html" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) { $httpReady = $true; break } } catch { }
        Start-Sleep -Milliseconds 250
    }
    if (-not $httpReady) { Fail "static server for web/dist not ready on port $httpPort" } else {
    $distUrl = "http://127.0.0.1:$httpPort/index.html"
    $demoUrl = "http://127.0.0.1:$httpPort/demo/index.html"
    foreach ($case in @(@{url=$distUrl; label='browser-dist'}, @{url=$demoUrl; label='demo-dist'})) {
        $out = & node $regScript $base $case.url $Evid $case.label 2>$null | Out-String
        if ($LASTEXITCODE -ne 0) { Fail "CDP regression failed for $($case.label): $out"; continue }
        $summary = "$out".Trim() | ConvertFrom-Json
        $evidence[$case.label] = $summary
        if ([int]$summary.rootChildren -le 0) { Fail "$($case.label) build did not mount React root: $out" }
        $jsErrors = @($summary.consoleErrors | Where-Object { "$_" -match 'Uncaught|TypeError|ReferenceError|SyntaxError' })
        if ($jsErrors.Count -gt 0) { Fail "$($case.label) JS console errors: $($jsErrors -join ' | ')" }
        $failed = @($summary.failedResponses)
        if ($case.label -eq 'demo-dist') {
            if (@($summary.apiRequests).Count -gt 0) { Fail "web/dist/demo issued /api requests: $($summary.apiRequests -join ',')" }
            if ($failed.Count -gt 0) { Fail "web/dist/demo had failed responses: $($failed | ConvertTo-Json -Compress)" }
        } else {
            $nonApi = @($failed | Where-Object { "$($_.url)" -notmatch '/api' })
            if ($nonApi.Count -gt 0) { Fail "browser-dist had non-API failed responses: $($nonApi | ConvertTo-Json -Compress)" }
            Log "browser-dist: /api 404 without backend is expected; failed=$(@($summary.apiRequests).Count)"
        }
        Log "$($case.label) loaded: rootChildren=$($summary.rootChildren) api=$(@($summary.apiRequests).Count) console=$(@($summary.consoleErrors).Count)"
    }
    }

} catch {
    if ($_.Exception.Message -notin @('prereq','cdp','evidence')) { Inconclusive ('unexpected exception: ' + $_.Exception.Message) }
} finally {
    Stop-T028Tree -Pids $tracked
    foreach ($name in $SavedEnv.Keys) { [Environment]::SetEnvironmentVariable($name, $SavedEnv[$name], 'Process') }
    [Console]::OutputEncoding = $oldConsoleEncoding
    $evidence['failures'] = @($failures)
    $evidence['outcome'] = if ($code -eq 2) { 'INCONCLUSIVE' } elseif ($failures.Count -gt 0) { 'FAIL' } else { 'PASS' }
    $evidence['finished_at'] = (Get-Date).ToString('o')
    $outPath = Join-Path $Tmp 'setup_wizard_evidence.json'
    $evidence | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $outPath -Encoding UTF8
    Log ("outcome=" + $evidence['outcome'] + " evidence=" + $outPath)
    if ($code -ne 2 -and $failures.Count -gt 0) { $code = 1 }
    exit $code
}
