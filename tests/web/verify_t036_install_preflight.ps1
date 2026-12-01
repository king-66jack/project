#requires -Version 5.1
<#
T-036 installed-runtime wiring acceptance (verify-only; writes exclusively under
tests/.tmp/t036).  Builds an installed-style tree with junctions (zero copy, zero
pip install, zero model load) to the existing dev venvs, launches the sidecar CLI
with the same env injection the Electron shell performs, then drives a synthetic
job through preflight only.  A junction failure is reported BLOCKED, never faked.
Exit codes: 0 PASS, 1 FAIL, 2 INCONCLUSIVE/BLOCKED.
#>
param()

$ErrorActionPreference = 'Stop'
$oldConsoleEncoding = [Console]::OutputEncoding
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Tmp = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t036'
$Evid = Join-Path $Tmp 'evidence'
New-Item -ItemType Directory -Path $Evid -Force | Out-Null
$logPath = Join-Path $Tmp 'verify.log'
$evidence = [ordered]@{}
$failures = New-Object System.Collections.ArrayList
$code = 0

function Log([string]$message) {
    $line = (Get-Date).ToString('o') + ' ' + $message
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
    Write-Host $line
}
function Fail([string]$message) { [void]$failures.Add($message); Log ('FAIL: ' + $message) }
function Blocked([string]$message) { Log ('BLOCKED: ' + $message); $script:code = 2; throw $message }

$SavedEnv = @{}
foreach ($name in @('STUDYHACK_PROJECT_ROOT','STUDYHACK_RUNTIME_ROOT','STUDYHACK_MODELS_DIR','STUDYHACK_JOBS_ROOT','STUDYHACK_VOICES_ROOT','STUDYHACK_DESKTOP_TOKEN','APPDATA','PATH','PYTHONPATH','PYTHONDONTWRITEBYTECODE','PYTHONNOUSERSITE')) {
    $SavedEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$sidecar = $null

try {
    $asrVenv = Join-Path $Repo 'server\asr\.venv'
    $ttsVenv = Join-Path $Repo 'server\tts\.venv'
    $backendPython = Join-Path $Repo 'server\.venv\Scripts\python.exe'
    $unpacked = Join-Path $Repo 'web\desktop\release\win-unpacked'
    foreach ($required in @($asrVenv, $ttsVenv, $backendPython, (Join-Path $unpacked 'resources\server'))) {
        if (-not (Test-Path -LiteralPath $required)) { Blocked "missing prerequisite: $required" }
    }
    $packedContext = Join-Path $unpacked 'resources\server\runner\context.py'
    $packedRunner = Join-Path $unpacked 'resources\server\runner\runner.py'
    $contextText = Get-Content -LiteralPath $packedContext -Raw
    $runnerText = Get-Content -LiteralPath $packedRunner -Raw
    if ($contextText -notmatch 'STUDYHACK_RUNTIME_ROOT' -or
        $contextText -notmatch 'STUDYHACK_MODELS_DIR' -or
        $runnerText -notmatch 'environment_not_installed' -or
        $runnerText -notmatch 'stage_env') {
        Fail 'packaged server code is stale (no T-036 wiring in context/runner)'
    }
    $builtShell = Join-Path $Repo 'web\desktop\build\sidecar.js'
    $js = Get-Content -LiteralPath $builtShell -Raw
    $evidence['shell_env_injection'] = @{
        'STUDYHACK_RUNTIME_ROOT' = $js.Contains('STUDYHACK_RUNTIME_ROOT')
        'STUDYHACK_MODELS_DIR'   = $js.Contains('STUDYHACK_MODELS_DIR')
    }
    if (-not $evidence['shell_env_injection']['STUDYHACK_RUNTIME_ROOT'] -or
        -not $evidence['shell_env_injection']['STUDYHACK_MODELS_DIR']) {
        Fail 'compiled sidecar.js lacks T-036 env injection'
    }
    Log 'prerequisites OK (win-unpacked resources/server carries new context/runner)'

    # ---- installed-style tree: resources/{server,pipeline,web/dist} ------------
    $install = Join-Path $Tmp 'win-unpacked'
    Remove-Item -LiteralPath $install -Recurse -Force -ErrorAction SilentlyContinue
    $resources = Join-Path $install 'resources'
    $installServer = Join-Path $resources 'server'
    foreach ($dir in @($installServer, (Join-Path $resources 'pipeline'), (Join-Path $resources 'web'))) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    foreach ($item in @('runner','api')) {
        Copy-Item -Path (Join-Path $Repo "server\$item") -Destination $installServer -Recurse -Force
    }
    foreach ($item in @('app.py','desktop.py','runtime_bootstrap.py','pyproject.toml')) {
        Copy-Item -Path (Join-Path $Repo "server\$item") -Destination $installServer -Force
    }
    Copy-Item -Path (Join-Path $Repo 'pipeline\config.yaml') -Destination (Join-Path $resources 'pipeline') -Force
    $evidence['install_resources'] = @('server','pipeline','web/dist')
    # dev venvs must NOT exist in the installed tree; runtime junctions stand in.
    foreach ($name in @('asr','tts')) {
        if (Test-Path -LiteralPath (Join-Path $installServer "$name\.venv")) {
            Fail "installed resources/server/$name/.venv must not exist"
        }
    }

    # ---- junctions: runtime\{asr,tts,server} -> existing dev venvs -------------
    $runtimeRoot = Join-Path $Tmp 'runtime'
    New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
    $junctionMap = [ordered]@{
        'asr'    = $asrVenv
        'tts'    = $ttsVenv
        'server' = (Join-Path $Repo 'server\.venv')  # sidecar bootstrap only
    }
    foreach ($name in $junctionMap.Keys) {
        $link = Join-Path $runtimeRoot $name
        if (Test-Path -LiteralPath $link) {
            cmd /c rmdir "`"$link`"" 2>&1 | Out-Null
        }
        $mk = cmd /c mklink /J "`"$link`"" "`"$($junctionMap[$name])`"" 2>&1
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $link)) {
            Blocked "mklink /J failed for $name (actual error: $($mk -join ' '))"
        }
    }
    $evidence['junctions'] = @($junctionMap.GetEnumerator() | ForEach-Object {
        "$($_.Key) -> $($_.Value)"
    })

    # ---- isolated data/appdata + model subdirs (empty, no model files) ---------
    $dataDir = Join-Path $Tmp 'data'
    $modelsDir = Join-Path $dataDir 'models'
    foreach ($sub in @('Qwen3-ASR-1.7B-hf','Qwen3-ForcedAligner-0.6B-hf','Fun-CosyVoice3-0.5B-2512')) {
        New-Item -ItemType Directory -Path (Join-Path $modelsDir $sub) -Force | Out-Null
    }
    $appData = Join-Path $Tmp 'appdata'
    # T-041：userData 随品牌为 <appData>\DubStudio；旧 %APPDATA%\studyHack 不再读取，
    # 这里只建新 userData 目录，不预置旧目录（负向语义：旧目录不再作为配置来源）。
    New-Item -ItemType Directory -Path (Join-Path $appData 'DubStudio') -Force | Out-Null
    $jobsDir = Join-Path $dataDir 'jobs'
    New-Item -ItemType Directory -Path $jobsDir -Force | Out-Null

    # ---- venv integrity: sampled hash manifest before any sidecar/probe run -----
    function Get-VenvHashManifest([string]$root) {
        $files = @()
        $cfg = Join-Path $root 'pyvenv.cfg'
        if (Test-Path -LiteralPath $cfg) { $files += $cfg }
        $files += @(Get-ChildItem -LiteralPath (Join-Path $root 'Scripts') -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
        $files += @(Get-ChildItem -LiteralPath (Join-Path $root 'Lib\site-packages') -Filter '*.pth' -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
        return @($files | Sort-Object | ForEach-Object {
            $h = (Get-FileHash -LiteralPath $_ -Algorithm SHA256).Hash
            "$([IO.Path]::GetFileName($_))|$((Get-Item -LiteralPath $_).Length)|$h"
        }) -join "`n"
    }
    $asrHashBefore = Get-VenvHashManifest $asrVenv
    $ttsHashBefore = Get-VenvHashManifest $ttsVenv

    # ---- launch sidecar with shell-equivalent env injection -------------------
    $env:APPDATA = $appData
    $env:STUDYHACK_PROJECT_ROOT = $resources
    $env:STUDYHACK_RUNTIME_ROOT = $runtimeRoot
    $env:STUDYHACK_MODELS_DIR = $modelsDir
    $env:STUDYHACK_JOBS_ROOT = $jobsDir
    $env:STUDYHACK_VOICES_ROOT = (Join-Path $dataDir 'voices')
    $env:STUDYHACK_DESKTOP_TOKEN = [guid]::NewGuid().ToString('N')
    $env:PYTHONPATH = $installServer
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTHONNOUSERSITE = '1'
    $readyFile = Join-Path $Tmp 'ready.json'
    Remove-Item -LiteralPath $readyFile -Force -ErrorAction SilentlyContinue
    $outLog = Join-Path $Tmp 'sidecar.stdout.log'
    $errLog = Join-Path $Tmp 'sidecar.stderr.log'
    $sidecar = Start-Process -FilePath $backendPython `
        -ArgumentList @('-m','desktop','--port','0','--ready-file',"`"$readyFile`"") `
        -WorkingDirectory $installServer -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $outLog -RedirectStandardError $errLog
    $ready = $null
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $readyFile) {
            try { $ready = Get-Content -LiteralPath $readyFile -Raw | ConvertFrom-Json; break } catch { }
        }
        Start-Sleep -Milliseconds 200
    }
    if ($null -eq $ready -or -not $ready.port) { Blocked 'sidecar ready-file never appeared; see sidecar.stderr.log' }
    $evidence['sidecar_port'] = $ready.port
    $headers = @{ 'X-StudyHack-Token' = $env:STUDYHACK_DESKTOP_TOKEN }
    $health = Invoke-WebRequest -Uri ("http://127.0.0.1:{0}/api/health" -f $ready.port) -Headers $headers -UseBasicParsing -TimeoutSec 10
    $evidence['health'] = "$($health.StatusCode) $($health.Content.Trim())"
    if ($health.StatusCode -ne 200 -or $health.Content.Trim() -ne '{"status":"ok"}') {
        Fail "sidecar /api/health unexpected: $($health.Content)"
    }
    $stderr = if (Test-Path -LiteralPath $errLog) { Get-Content -LiteralPath $errLog -Raw } else { '' }
    if ($stderr -match '环境未安装，请运行环境自检') {
        Fail "sidecar startup preflight unexpectedly failed: $stderr"
    }
    Log "sidecar up on port $($ready.port), health OK, no startup preflight error"

    # ---- synthetic task: reaches preflight with source=runtime, no Popen -------
    $probe = Join-Path $Evid 'preflight_probe.py'
    @'
import json, sys, time
from pathlib import Path
from runner import JobStore, Runner, RunnerSettings
from runner.context import MODELS_DIR_ENV
resources, jobs = Path(sys.argv[1]), Path(sys.argv[2])
settings = RunnerSettings.default(resources)
settings.jobs_root = jobs
store = JobStore(settings.jobs_root)
spawns = []
class NoProcess:
    def __init__(self, *a, **k): pass
    @property
    def active_pid(self): return None
    def kill_active(self): return None
    def run(self, *a, **k):
        spawns.append(k.get('env_extra'))
        raise RuntimeError('a stage child must never be spawned by this probe')
runner = Runner(store=store, settings=settings, plans=(),
                process_factory=lambda flag: NoProcess(), reconcile_on_start=False)
paths = store.paths('t036-probe').ensure()
(paths.input / 'source.mp4').write_bytes(b'synthetic mp4\n')
store.create('t036-probe', voice_id='voice_odette')
report = {
    'repo_root': str(settings.repo_root),
    'runtime_root': str(settings.runtime_root),
    'asr_python': str(settings.asr_python), 'asr_source': settings.asr_source,
    'tts_python': str(settings.tts_python), 'tts_source': settings.tts_source,
    'models_dir': str(settings.effective_models_dir()),
    'models_dir_source': settings.models_dir_source,
    'stage_env': runner.stage_env(),
    'preflight': runner.preflight(),
}
runner.start()
runner.submit('t036-probe')
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    state = store.load('t036-probe')
    if state.is_terminal:
        break
    time.sleep(0.02)
runner.stop()
state = store.load('t036-probe')
report['job_status'] = state.status
report['job_error'] = state.error
report['popen_calls'] = len(spawns)
print('T036_PROBE=' + json.dumps(report, ensure_ascii=True))
'@ | Set-Content -LiteralPath $probe -Encoding UTF8

    function Invoke-Probe([string]$tag) {
        $raw = & $backendPython $probe $resources $jobsDir 2>&1 | Out-String
        $line = ($raw -split "`n" | Where-Object { $_ -like 'T036_PROBE=*' } | Select-Object -Last 1)
        if (-not $line) { Blocked "probe produced no report ($tag): $raw" }
        $data = $line.Substring('T036_PROBE='.Length).Trim() | ConvertFrom-Json
        Set-Content -LiteralPath (Join-Path $Evid "probe_$tag.json") -Value ($data | ConvertTo-Json -Depth 6) -Encoding UTF8
        return $data
    }

    $positive = Invoke-Probe 'runtime_ok'
    $evidence['positive'] = $positive
    if (@($positive.preflight).Count -ne 0) { Fail "preflight not empty with runtime junctions: $($positive.preflight -join '；')" }
    if ($positive.asr_source -ne 'runtime' -or $positive.tts_source -ne 'runtime') {
        Fail "source must be runtime, got asr=$($positive.asr_source) tts=$($positive.tts_source)"
    }
    if ($positive.models_dir -ne $modelsDir -or $positive.models_dir_source -ne 'env') {
        Fail "models_dir must be injected env, got $($positive.models_dir) ($($positive.models_dir_source))"
    }
    if ($positive.stage_env.'STUDYHACK_MODELS_DIR' -ne $modelsDir) { Fail 'stage_env did not carry STUDYHACK_MODELS_DIR' }
    if ($positive.job_status -ne 'succeeded' -or $null -ne $positive.job_error) {
        Fail "synthetic job did not pass preflight: $($positive.job_status) $($positive.job_error)"
    }
    if ($positive.popen_calls -ne 0) { Fail 'synthetic job spawned a stage child (model run forbidden)' }

    # ---- junction removal -> preflight must hard-fail, no fake pass, no copy ---
    $ttsLink = Join-Path $runtimeRoot 'tts'
    $rmOut = cmd /c rmdir "`"$ttsLink`"" 2>&1
    if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $ttsLink)) {
        Blocked "cannot remove tts junction (actual error: $($rmOut -join ' '))"
    }
    if (-not (Test-Path -LiteralPath $ttsVenv)) { Fail 'tts junction removal damaged the target venv' }
    $negative = Invoke-Probe 'runtime_missing'
    $evidence['negative'] = $negative
    $negText = (@($negative.preflight) -join '；')
    if (@($negative.preflight).Count -eq 0) { Fail 'preflight empty after removing tts junction' }
    if ($negText -notmatch '环境未安装，请运行环境自检') { Fail "negative preflight lacks Chinese hard-fail hint: $negText" }
    if ($negative.job_status -ne 'failed' -or $negative.job_error.code -ne 'environment_not_installed') {
        Fail "negative job error code unexpected: $($negative.job_status) $($negative.job_error)"
    }
    $evidence['venv_hash_unchanged'] = @{
        'asr' = ((Get-VenvHashManifest $asrVenv) -eq $asrHashBefore)
        'tts' = ((Get-VenvHashManifest $ttsVenv) -eq $ttsHashBefore)
    }
    if (-not $evidence['venv_hash_unchanged']['asr'] -or -not $evidence['venv_hash_unchanged']['tts']) {
        Fail 'dev venv file hashes changed (violates zero-install/zero-modify)'
    }
} catch {
    if ($code -ne 2) { Fail $_.Exception.Message }
} finally {
    if ($sidecar -and -not $sidecar.HasExited) {
        cmd /c taskkill /PID $sidecar.Id /T /F 2>&1 | Out-Null
    }
    foreach ($name in $SavedEnv.Keys) {
        if ($null -eq $SavedEnv[$name]) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($name, $SavedEnv[$name], 'Process') }
    }
    $evidence['failures'] = @($failures)
    $evidence['result'] = if ($code -eq 2) { 'BLOCKED' } elseif ($failures.Count -gt 0) { 'FAIL' } else { 'PASS' }
    $evidencePath = Join-Path $Evid 'evidence.json'
    $evidence | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $evidencePath -Encoding UTF8
    Log ("result=$($evidence['result']) evidence=$evidencePath")
    [Console]::OutputEncoding = $oldConsoleEncoding
    if ($code -eq 0 -and $failures.Count -gt 0) { $code = 1 }
    exit $code
}
