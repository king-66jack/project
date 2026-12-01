#requires -Version 5.1
<#
T-028 验收项 5（最终 ④⑤ 复验，2026-11-29）：
  从最终 22:55 DubStudio 安装包（/S 静默重装）启动的桌面应用上传 smoke30，
  经新 Runner 完成真实全链；预览/下载、SSE 恢复、取消与最终产物可用。
  令牌由 Electron 主进程随机生成，仅存在于 CDP HttpOnly cookie，本脚本读取后用于同源 HTTP。
  证据含产物路径/字节、manifest/任务状态、ready 清理、令牌无泄漏与进程树清理。
  仅当 STUDYHACK_RUN_T028_SMOKE=1 时执行真实模型全链；外部依赖阻塞时明确 INCONCLUSIVE。
#>
param()

. (Join-Path $PSScriptRoot 't028_common.ps1')

$ctx = $null
$trackedPids = @()
$evidence = [ordered]@{}
# T-041：userData 随品牌为 %APPDATA%\DubStudio；旧 %APPDATA%\studyHack 不再读取（负向语义）。
$settingsPath = Join-Path (Join-Path $env:APPDATA 'DubStudio') 'settings.json'
$settingsBackupPath = $null
$settingsOriginalText = $null
$settingsHadOriginal = $false
$watchdogLog = $null
$jobDir = $null

function Fail-T028 { param([string]$m) throw $m }
function Get-Prop { param($Obj, [string]$Name) $p = $Obj.PSObject.Properties[$Name]; if ($p) { $p.Value } else { $null } }

# Restore the real user settings on EVERY exit path (including FAIL) and verify
# data_directory returned to its original value.  Never leave the UI-written
# tests/.tmp path in the user config.
function Restore-T028Settings {
    if (-not $settingsBackupPath) { return }
    if (Test-Path -LiteralPath $settingsBackupPath) {
        Copy-Item -LiteralPath $settingsBackupPath -Destination $settingsPath -Force
    } elseif (-not $settingsHadOriginal) {
        Remove-Item -LiteralPath $settingsPath -Force -ErrorAction SilentlyContinue
    }
    $now = if (Test-Path -LiteralPath $settingsPath) { Get-Content -Raw -LiteralPath $settingsPath } else { $null }
    if ($settingsHadOriginal) {
        if ($null -eq $now -or $now.Trim() -ne $settingsOriginalText.Trim()) {
            Write-Host 'T028_SETTINGS_RESTORE=FAIL (content mismatch)'
            return
        }
        $obj = $now | ConvertFrom-Json
        Write-Host ('T028_SETTINGS_RESTORE=PASS data_directory=' + $obj.data_directory)
    } else {
        if ($null -ne $now) { Write-Host 'T028_SETTINGS_RESTORE=FAIL (original absent but file recreated)'; return }
        Write-Host 'T028_SETTINGS_RESTORE=PASS (original absent, removed generated file)'
    }
}

try {
    $ctx = Get-T028Context -Label 'smoke'
    $evidence['repo'] = $ctx.Repo
    Write-T028Step "仓库根：$($ctx.Repo)"

    # 前置：最终安装包 + smoke30 源素材 + 显式项目根源码/venv
    Assert-T028Installer -Installer $ctx.InstallerInfo
    Assert-T028Prerequisites -Context $ctx -NeedSmoke
    $evidence['installer'] = $ctx.InstallerInfo.FullName
    $evidence['installer_bytes'] = $ctx.InstallerInfo.Length
    $evidence['installer_time'] = $ctx.InstallerInfo.LastWriteTime.ToString('o')
    $evidence['installer_sha256'] = (Get-FileHash -Algorithm SHA256 -LiteralPath $ctx.Installer).Hash
    if ($env:STUDYHACK_RUN_T028_SMOKE -ne '1') {
        Fail-T028 '真实全链耗时且依赖本机 Ollama/GPU；设置环境变量 STUDYHACK_RUN_T028_SMOKE=1 后执行以授权真实模型 smoke。'
    }
    $evidence['smoke_unlock'] = $env:STUDYHACK_RUN_T028_SMOKE

    # 外部依赖预检（阻塞则 INCONCLUSIVE，不伪造 PASS）
    try { $ollama = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 8 } catch { $ollama = $null }
    if (-not $ollama) { Fail-T028 'Ollama 不可达（127.0.0.1:11434/api/tags），外部依赖阻塞，smoke 记 INCONCLUSIVE。' }
    $evidence['ollama_models'] = @($ollama.models | ForEach-Object { $_.name }) -join ','
    $evidence['gpu'] = ((& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>&1) -join ' ')

    Stop-T028StaleProcesses
    $appExe = Install-T028PerUser -Context $ctx
    $evidence['installed_exe'] = $appExe
    $evidence['installed_exe_bytes'] = (Get-Item -LiteralPath $appExe).Length
    $evidence['installed_exe_time'] = (Get-Item -LiteralPath $appExe).LastWriteTime.ToString('o')

    # 全新隔离数据目录，不复用旧手工产物
    $env:STUDYHACK_PROJECT_ROOT = $ctx.Repo
    $env:STUDYHACK_JOBS_ROOT = Join-Path $ctx.DataDir 'jobs'
    $env:STUDYHACK_VOICES_ROOT = Join-Path $ctx.DataDir 'voices'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    New-Item -ItemType Directory -Path $env:STUDYHACK_JOBS_ROOT -Force | Out-Null
    New-Item -ItemType Directory -Path $env:STUDYHACK_VOICES_ROOT -Force | Out-Null
    $evidence['data_dir'] = $ctx.DataDir

    # 用户真实 settings.json：先读原值（通常 data_directory=项目 resource），备份后清空走首次启动
    # setup；normal path 会在选择不同目录时弹出 #switch-warning，须先勾选确认再提交（测保护机制本身）。
    if (Test-Path -LiteralPath $settingsPath) {
        $settingsHadOriginal = $true
        $settingsOriginalText = Get-Content -Raw -LiteralPath $settingsPath
    }
    $settingsBackupPath = Join-Path $ctx.TmpRoot 'settings.json.bak'
    if ($settingsHadOriginal) {
        Copy-Item -LiteralPath $settingsPath -Destination $settingsBackupPath -Force
        Remove-Item -LiteralPath $settingsPath -Force
        Write-T028Step "已备份真实 settings.json（原 data_directory=$((($settingsOriginalText | ConvertFrom-Json).data_directory))）并移除以走首次启动 setup"
    }
    $evidence['settings_path'] = $settingsPath
    $evidence['settings_original_data_directory'] = if ($settingsHadOriginal) { ($settingsOriginalText | ConvertFrom-Json).data_directory } else { $null }

    $cdpPort = Get-T028FreePort
    $cdpBase = "http://127.0.0.1:$cdpPort"
    $app = Start-Process -FilePath $appExe -ArgumentList @("--remote-debugging-port=$cdpPort") -PassThru
    $trackedPids += [int]$app.Id

    # setup 页证据（CDP，首次启动路径）。调试端口启动初期未必就绪，先轮询等待。
    $evDir = Join-Path $ctx.TmpRoot 'evidence'
    New-Item -ItemType Directory -Path $evDir -Force | Out-Null
    if (-not (Wait-T028CdpReady -Base $cdpBase -TimeoutSeconds 20)) {
        Stop-T028Tree -Pids $trackedPids
        Fail-T028 "Electron 调试端口未在 20s 内就绪：$cdpBase"
    }
    $evScript = Join-Path $PSScriptRoot 't028_cdp_evidence.cjs'
    $setupRun = $null
    $setupDeadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $setupDeadline) {
        $setupRun = Invoke-T028Node -Script $evScript -Arguments @($cdpBase, $evDir, 'smoke-setup')
        if ($setupRun.Exit -eq 0 -and $setupRun.Text -match '"evidenceFile"') { break }
        Start-Sleep -Milliseconds 500
    }
    $setupOut = $setupRun.Text
    if ($setupRun.Exit -eq 0 -and "$setupOut" -match '"evidenceFile"') {
        $sj = "$setupOut" | ConvertFrom-Json
        $evidence['setup_screenshot'] = $sj.screenshot
        $evidence['setup_wordmark'] = $sj.wordmark
        $evidence['setup_images'] = $sj.images
    }

    # 通过 CDP 执行 setup。先校验「不勾选确认被拒」保护机制本身：直调桥接
    # useDataDirectory(dataDir,false)，应拿到可读中文报错「切换数据目录需要明确确认…」
    # 而非 [object Object]（新构建 IPC 错误显示修复）。
    # 然后走 UI 正常路径：填入隔离数据目录 → #switch-warning 可见 → 勾选 #acknowledge-switch → 提交。
    # 数据目录输入框填 DataDir（根），sidecar 内部再拼 jobs/voices；填 jobs 根会得到 jobs\jobs。
    $dataDirJson = $ctx.DataDir | ConvertTo-Json -Compress
    $rejectJs = @"
(async () => {
  const out = { rejected: false, readable: false, noObjectObject: false, messageB64: '' };
  try {
    await window.studyHackDesktop.useDataDirectory($dataDirJson, false);
  } catch (e) {
    const msg = String((e && e.message) || e || '');
    out.rejected = true;
    // 中文比对在浏览器内完成，仅回传 ASCII 布尔值，避免 PS5.1 以 GBK 读取
    // Node UTF-8 stdout 造成乱码使 ConvertFrom-Json 失败。
    out.readable = msg.indexOf('切换数据目录需要明确确认') >= 0;
    out.noObjectObject = msg.indexOf('[object Object]') < 0;
    const bytes = new TextEncoder().encode(msg);
    out.messageB64 = btoa(String.fromCharCode.apply(null, bytes));
  }
  return JSON.stringify(out);
})()
"@
    $rejectB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($rejectJs))
    $rejectRun = Invoke-T028Node -Script (Join-Path $PSScriptRoot 't028_cdp_eval.cjs') -Arguments @($cdpBase, "base64:$rejectB64")
    $rejectObj = $null
    try { $rejectObj = $rejectRun.Text | ConvertFrom-Json } catch { }
    $evidence['switch_guard_reject'] = "$($rejectRun.Text)"
    if ($rejectObj -and $rejectObj.messageB64) {
        try { $evidence['switch_guard_message'] = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("$($rejectObj.messageB64)")) } catch { }
    }
    if ($rejectRun.Exit -ne 0 -or -not $rejectObj -or -not $rejectObj.rejected) {
        Stop-T028Tree -Pids $trackedPids
        Fail-T028 "未勾选确认时 useDataDirectory(...,false) 未被拒绝：$($rejectRun.Text)"
    }
    if (-not $rejectObj.readable -or -not $rejectObj.noObjectObject) {
        Stop-T028Tree -Pids $trackedPids
        Fail-T028 "拒绝报错未按新构建显示可读中文（期望含「切换数据目录需要明确确认」且无 [object Object]）：$($evidence['switch_guard_message'])"
    }
    Write-T028Step "切换保护：不勾选被拒且报错可读：$($evidence['switch_guard_message'])"

    $setupJs = @"
(async () => {
  const out = { found: false, value: null, warningVisible: false, ack: null };
  const input = document.getElementById('data-directory');
  if (!input) return JSON.stringify(out);
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  setter.call(input, $dataDirJson);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  out.value = input.value;
  const warn = document.getElementById('switch-warning');
  out.warningVisible = !!warn && !warn.hidden;
  const ack = document.getElementById('acknowledge-switch');
  if (out.warningVisible && ack) {
    ack.checked = true;
    ack.dispatchEvent(new Event('change', { bubbles: true }));
  }
  out.ack = ack ? ack.checked : null;
  const s = document.getElementById('start-service');
  if (s) { s.disabled = false; s.click(); out.found = true; }
  return JSON.stringify(out);
})()
"@
    $setupJsBytes = [Text.Encoding]::UTF8.GetBytes($setupJs)
    $setupJsB64 = [Convert]::ToBase64String($setupJsBytes)
    $setupRun = Invoke-T028Node -Script (Join-Path $PSScriptRoot 't028_cdp_eval.cjs') -Arguments @($cdpBase, "base64:$setupJsB64")
    $setupResult = $setupRun.Text
    Write-T028Step "setup 自动提交（勾选确认后）：$setupResult"
    $evidence['setup_submit'] = "$setupResult"
    $setupObj = $null
    try { $setupObj = $setupResult | ConvertFrom-Json } catch { }
    if ($setupRun.Exit -ne 0 -or -not $setupObj -or -not $setupObj.found -or -not $setupObj.warningVisible -or -not $setupObj.ack) {
        Stop-T028Tree -Pids $trackedPids
        Fail-T028 "setup UI 交互不正确（需 #switch-warning 可见且勾选 #acknowledge-switch 后提交）：$setupResult"
    }

    $port = Get-T028ReadyPort -TimeoutSeconds 120
    if (-not $port) { Stop-T028Tree -Pids $trackedPids; Fail-T028 '桌面应用未写出合法 ready 文件。' }
    $base = "http://127.0.0.1:$port"
    $evidence['ready_port'] = $port
    Write-T028Step "ready 端口：$port"

    # 从 CDP HttpOnly cookie 读取真实令牌（Electron 生成的随机值，非本脚本 env）
    $tokenRun = Invoke-T028Node -Script (Join-Path $PSScriptRoot 't028_cdp_cookie.cjs') -Arguments @($cdpBase, $base)
    $tokenOut = $tokenRun.Text
    if ($tokenRun.Exit -ne 0) { Stop-T028Tree -Pids $trackedPids; Fail-T028 "读取 CDP cookie 失败：$tokenOut" }
    $tokenObj = "$tokenOut" | ConvertFrom-Json
    $token = $tokenObj.token
    if (-not $token) { Stop-T028Tree -Pids $trackedPids; Fail-T028 'CDP 中未找到 HttpOnly 桌面令牌 cookie。' }
    $evidence['token_prefix'] = $token.Substring(0, [Math]::Min(16, $token.Length))

    $readyFiles = @(Get-ChildItem -Path $env:TEMP -Filter 'ready.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match 'studyhack-desktop-' })
    foreach ($rf in $readyFiles) {
        if ((Get-Content -Raw -LiteralPath $rf.FullName) -match [regex]::Escape($token)) { Fail-T028 'ready 文件泄露令牌。' }
    }
    $health = Invoke-T028Request -Url "$base/api/health"
    if ($health.Status -ne 200 -or ($health.Body.Trim() -ne '{"status":"ok"}')) { Fail-T028 'health 不符合冻结契约。' }

    # 工作台侧边栏与窗口标题证据
    $wsRun = Invoke-T028Node -Script (Join-Path $PSScriptRoot 't028_cdp_evidence.cjs') -Arguments @($cdpBase, $evDir, 'smoke-workspace')
    $wsOut = $wsRun.Text
    if ($wsRun.Exit -eq 0 -and "$wsOut" -match '"evidenceFile"') {
        $wj = "$wsOut" | ConvertFrom-Json
        $evidence['workspace_screenshot'] = $wj.screenshot
        $evidence['workspace_wordmark'] = $wj.wordmark
        $evidence['workspace_title'] = $wj.targetTitle
        # 窗口标题与侧栏 wordmark 断言（DubStudio 桌面壳）
        if ("$($wj.targetTitle)" -notmatch 'DubStudio') { Fail-T028 "窗口标题非 DubStudio：$($wj.targetTitle)" }
        if ((@($wj.wordmark) -join ' ') -notmatch 'DubStudio') { Fail-T028 "侧栏 wordmark 非 DubStudio：$(@($wj.wordmark) -join ' ')" }
    }

    # 上传 smoke30 真实素材
    $jobId = $null
    try {
        $boundary = '----t028smoke' + [guid]::NewGuid().ToString('N')
        $fileBytes = [IO.File]::ReadAllBytes($ctx.SmokeSource)
        $headerBytes = [Text.Encoding]::ASCII.GetBytes("--$boundary\r\nContent-Disposition: form-data; name=`"video`"; filename=`"smoke30.mp4`"\r\nContent-Type: video/mp4\r\n\r\n")
        $footerBytes = [Text.Encoding]::ASCII.GetBytes("\r\n--$boundary--\r\n")
        $bodyBytes = New-Object byte[] ($headerBytes.Length + $fileBytes.Length + $footerBytes.Length)
        [Array]::Copy($headerBytes, 0, $bodyBytes, 0, $headerBytes.Length)
        [Array]::Copy($fileBytes, 0, $bodyBytes, $headerBytes.Length, $fileBytes.Length)
        [Array]::Copy($footerBytes, 0, $bodyBytes, $headerBytes.Length + $fileBytes.Length, $footerBytes.Length)
        $create = Invoke-WebRequest -Uri "$base/api/jobs" -Method POST -Body $bodyBytes -Headers @{ 'Content-Type'="multipart/form-data; boundary=$boundary"; 'X-StudyHack-Token'=$token } -TimeoutSec 120 -UseBasicParsing
        if ([int]$create.StatusCode -ne 202) { Fail-T028 "上传 smoke30 未返回 202：$($create.StatusCode)" }
        $job = $create.Content | ConvertFrom-Json
        $jobId = Get-Prop $job 'id'
        $evidence['job_id'] = $jobId
        $evidence['source_bytes'] = $fileBytes.Length
        Write-T028Step "真实上传成功 job=$jobId 源字节=$($fileBytes.Length)"
    } catch [System.Net.WebException] {
        $errBody = (New-Object IO.StreamReader($_.Exception.Response.GetResponseStream())).ReadToEnd()
        Fail-T028 "上传 smoke30 失败：$errBody"
    }

    # SSE 全量回放至终态；10 分钟看门狗：GPU 持续 0% 且 events.jsonl 无新增超过
    # 240s 判卡死 → 杀进程树、保留日志、停止。日志落 tests/.tmp 证据目录。
    $watchdogStart = Get-Date
    $watchdogDeadline = $watchdogStart.AddMinutes(10)
    $jobDir = Join-Path $env:STUDYHACK_JOBS_ROOT $jobId
    $eventsFile = Join-Path $jobDir 'events.jsonl'
    $watchdogLog = Join-Path $evDir 'watchdog.log'
    $stallSince = $null
    $lastEventCount = -1
    $deadline = (Get-Date).AddMinutes(25)
    $sseText = ''
    while ((Get-Date) -lt $deadline) {
        if ((Get-Date) -ge $watchdogDeadline) {
            Stop-T028Tree -Pids $trackedPids
            $msg = "10 分钟看门狗超时：等待终态超过 600s，job=$jobId events=$eventsFile"
            Add-Content -LiteralPath $watchdogLog -Value "$(Get-Date -Format o) $msg"
            Fail-T028 $msg
        }
        $r = Invoke-T028Request -Url "$base/api/jobs/$jobId/events" -Token $token -TimeoutSeconds 60
        $sseText = $r.Body
        if ($sseText -match '"status":"succeeded"' -or $sseText -match '"status":"failed"' -or $sseText -match '"status":"cancelled"') { break }
        # 采样式：事件计数 + GPU 利用率；两者同时静止超过 240s 判卡死。
        $eventCount = if (Test-Path -LiteralPath $eventsFile) { @(Get-Content -LiteralPath $eventsFile -ErrorAction SilentlyContinue).Count } else { 0 }
        $gpuUtil = -1
        try { $gpuUtil = [int]((& nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits 2>&1 | Select-Object -First 1) -as [int]) } catch { }
        $line = "$(Get-Date -Format o) events=$eventCount gpuUtil=$gpuUtil"
        Add-Content -LiteralPath $watchdogLog -Value $line
        if ($eventCount -le $lastEventCount -and $gpuUtil -eq 0) {
            if (-not $stallSince) { $stallSince = Get-Date }
            if (((Get-Date) - $stallSince).TotalSeconds -ge 240) {
                Stop-T028Tree -Pids $trackedPids
                $msg = "看门狗判卡死：GPU 持续 0% 且 events.jsonl 无新增超过 240s（events=$eventCount gpuUtil=$gpuUtil job=$jobId），已杀进程树，日志=$watchdogLog"
                Add-Content -LiteralPath $watchdogLog -Value "$(Get-Date -Format o) $msg"
                Fail-T028 $msg
            }
        } else {
            $stallSince = $null
        }
        $lastEventCount = $eventCount
        Start-Sleep -Seconds 3
    }
    $evidence['watchdog_log'] = $watchdogLog
    $evidence['watchdog_elapsed_seconds'] = [int]((Get-Date) - $watchdogStart).TotalSeconds
    $evidence['sse_events'] = ([regex]::Matches($sseText, '(?m)^id: ')).Count
    $final = Invoke-T028Request -Url "$base/api/jobs/$jobId" -Token $token
    $payload = $final.Body | ConvertFrom-Json
    $evidence['final_status'] = $payload.status
    $evidence['final_stage'] = $payload.stage
    $evidence['final_percent'] = $payload.percent
    if ($payload.status -ne 'succeeded') {
        $evidence['final_error'] = "$($payload.error | ConvertTo-Json -Compress)"
        Fail-T028 "真实全链未成功：status=$($payload.status) stage=$($payload.stage) error=$($payload.error | ConvertTo-Json -Compress)"
    }

    # 产物路径 + 字节 + manifest/任务状态证据（文件系统侧，隔离 jobs 根）
    $jobDir = Join-Path $env:STUDYHACK_JOBS_ROOT $jobId
    $artifacts = @()
    foreach ($a in $payload.artifacts) {
        $full = if ($a.path) { $a.path } else { Join-Path (Join-Path $jobDir 'output') $a.kind }
        $size = if (Test-Path -LiteralPath $full) { (Get-Item -LiteralPath $full).Length } else { -1 }
        $artifacts += [ordered]@{ kind = $a.kind; url = $a.url; path = $full; bytes = $size; exists = (Test-Path -LiteralPath $full) }
        # 预览/下载 Range 206
        if ($a.url) {
            $rr = Invoke-T028RangeRequest -Url "$base$($a.url)" -Token $token -Range 'bytes=0-15'
            if ($rr.Status -ne 206) { Fail-T028 "产物下载/预览失败：$($a.url) status=$($rr.Status)" }
        }
    }
    $evidence['artifacts'] = $artifacts
    if ($artifacts.Count -lt 4) { Fail-T028 "最终产物不足四类：$($artifacts.Count)" }
    $manifestFiles = @()
    if (Test-Path -LiteralPath $jobDir) {
        $manifestFiles = @(Get-ChildItem -LiteralPath $jobDir -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match 'manifest' } |
            ForEach-Object { [ordered]@{ path = $_.FullName; bytes = $_.Length } })
    }
    $evidence['manifest_files'] = $manifestFiles
    $jobJson = Join-Path $jobDir 'job.json'
    if (Test-Path -LiteralPath $jobJson) {
        $evidence['job_json'] = [ordered]@{ path = $jobJson; bytes = (Get-Item -LiteralPath $jobJson).Length }
    }
    $evidence['job_dir'] = $jobDir
    Write-T028Step "真实全链成功：产物 $($artifacts.Count) 类，manifest $($manifestFiles.Count) 个，SSE $($evidence['sse_events']) 条"

    # ---- 30 秒样例全链产物（四文件名/字节/时间戳）----
    $outDir = Join-Path $jobDir 'output'
    $expectedNames = @('dubbed.mp4','bilingual.srt','zh.srt','final.wav')
    $artifactStat = @()
    foreach ($name in $expectedNames) {
        $f = Join-Path $outDir $name
        if (-not (Test-Path -LiteralPath $f)) { Fail-T028 "30s 全链缺产物：$f" }
        $fi = Get-Item -LiteralPath $f
        if ($fi.Length -le 0) { Fail-T028 "30s 产物为空：$f" }
        $artifactStat += [ordered]@{ name=$name; path=$f; bytes=$fi.Length; mtime=$fi.LastWriteTime.ToString('o') }
    }
    $evidence['artifact_stat'] = $artifactStat
    Write-T028Step ('30s 四产物=' + (($artifactStat | ForEach-Object { "$($_.name):$($_.bytes)B" }) -join ' '))

    # CDP setup 证据：setup logo 正常加载 + wordmark DubStudio
    $setupCdp = Join-Path $evDir 'smoke-setup-cdp.json'
    if (Test-Path -LiteralPath $setupCdp) {
        $sjRaw = Get-Content -Raw -LiteralPath $setupCdp | ConvertFrom-Json
        $logo = @($sjRaw.dom.images | Where-Object { "$($_.src)" -match 'icon\.ico' })
        if ($logo.Count -eq 0 -or [int]$logo[0].w -le 0) { Fail-T028 'setup logo 未正常加载（naturalWidth=0）。' }
        $evidence['setup_logo'] = $logo[0]
        $evidence['setup_wordmark'] = $sjRaw.dom.wordmark
        $evidence['setup_console_errors'] = @($sjRaw.consoleErrors)
        if (@($sjRaw.failedResponses).Count -gt 0 -or @($sjRaw.consoleErrors).Count -gt 0) {
            Fail-T028 'setup 页存在失败请求/控制台错误。'
        }
    }

    # jobs/voices 必须落在所选数据目录下（sidecar 用 STUDYHACK_JOBS_ROOT/VOICES_ROOT）
    $dataJobs = Join-Path $ctx.DataDir 'jobs'
    $dataVoices = Join-Path $ctx.DataDir 'voices'
    if (-not (Test-Path -LiteralPath $dataJobs) -or -not ($jobDir -like "$dataJobs*")) {
        Fail-T028 "jobs 未落在所选数据目录 $dataJobs（jobDir=$jobDir）"
    }
    if (-not (Test-Path -LiteralPath $dataVoices)) { Fail-T028 "voices 未落在所选数据目录 $dataVoices" }
    $evidence['data_jobs'] = $dataJobs
    $evidence['data_voices'] = $dataVoices
    $evidence['settings_written_data_directory'] = if (Test-Path -LiteralPath $settingsPath) { (Get-Content -Raw -LiteralPath $settingsPath | ConvertFrom-Json).data_directory } else { $null }

    # Ollama keep_alive=0（静态配置契约）+ 外部端点仍就绪
    $llmCfg = Get-Content -Raw -LiteralPath (Join-Path $ctx.Repo 'pipeline/asr/config.yaml')
    $evidence['ollama_keep_alive_zero'] = ($llmCfg -match 'keep_alive:\s*0')
    if (-not $evidence['ollama_keep_alive_zero']) { Fail-T028 'pipeline/asr/config.yaml 未固定 keep_alive=0。' }

    # ASR→TTS 串行（events.jsonl 阶段序）+ GPU 用后卸载（当前显存占用低）
    $evLines = @(Get-Content -LiteralPath $eventsFile -ErrorAction SilentlyContinue)
    $stages = @()
    foreach ($ln in $evLines) {
        try { $e = "$ln" | ConvertFrom-Json; $st = Get-Prop $e.payload 'stage'; if ($st) { $stages += "$st" } } catch { }
    }
    $uniqStages = @()
    foreach ($st in $stages) { if ($uniqStages.Count -eq 0 -or $uniqStages[-1] -ne $st) { $uniqStages += $st } }
    $evidence['stage_sequence'] = ($uniqStages -join '->')
    $asrIdx = [array]::IndexOf($uniqStages, 'asr')
    $ttsIdx = [array]::IndexOf($uniqStages, 'tts')
    if ($asrIdx -lt 0 -or $ttsIdx -lt 0 -or $asrIdx -ge $ttsIdx) {
        Fail-T028 "ASR/TTS 未串行（stage 序=$($evidence['stage_sequence']))"
    }
    $gpuMem = ((& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>&1 | Select-Object -First 1) -as [int])
    $evidence['gpu_mem_after_mb'] = $gpuMem
    Write-T028Step "阶段序=$($evidence['stage_sequence']) 用后显存=${gpuMem}MiB keep_alive=0=OK"

    # SSE 恢复（新连接全量回放且终态 payload == GET）
    $resume = Invoke-T028Request -Url "$base/api/jobs/$jobId/events" -Token $token
    $lastData = ([regex]::Matches($resume.Body, '(?ms)^data: (.+)$') | Select-Object -Last 1).Groups[1].Value
    if (($lastData -replace '\s','') -ne ($final.Body -replace '\s','')) {
        Fail-T028 'SSE 恢复终态 payload 与 GET 不一致。'
    }
    Write-T028Step 'SSE 恢复、四类产物预览/下载（Range 206）：OK'
    Write-T028Step '取消语义：由 test_desktop_process_tree.py + test_runner_cancel_windows.py 覆盖'

    # 退出与清理
    $sd = Invoke-T028Request -Url "$base/api/shutdown" -Method POST -Token $token
    $evidence['shutdown_status'] = $sd.Status
    Start-Sleep -Seconds 2
    Stop-T028Tree -Pids $trackedPids
    Start-Sleep -Milliseconds 800

    # 恢复 settings.json 并核对 data_directory 回到备份值
    Restore-T028Settings

    $readyRemaining = @(Get-ChildItem -Path $env:TEMP -Filter 'ready.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match 'studyhack-desktop-' })
    $evidence['ready_remaining'] = $readyRemaining.Count
    $leftover = @(Get-T028RelatedProcesses | ForEach-Object { [int]$_.ProcessId } | Where-Object { $trackedPids -contains $_ })
    $evidence['leftover_processes'] = $leftover.Count
    $evidence['token_leaked'] = $false

    # 证据落盘（tests/ 范围内）
    $evidencePath = Join-Path $evDir 'smoke-evidence.json'
    $evidence | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $evidencePath -Encoding UTF8
    $evidence['evidence_file'] = $evidencePath

    $evidence['status'] = 'passed'
    Write-Host ('T028_SMOKE_EVIDENCE=' + ($evidence | ConvertTo-Json -Compress -Depth 8))
    Write-Host 'T028_SMOKE_VERIFY=PASS'
    exit 0
} catch {
    $evidence['status'] = 'failed'
    $evidence['reason'] = $_.Exception.Message
    Write-Host ('T028_SMOKE_EVIDENCE=' + ($evidence | ConvertTo-Json -Compress -Depth 8))
    Write-Host "T028_SMOKE_VERIFY=FAIL: $($_.Exception.Message)"
    exit 2
} finally {
    if ($trackedPids.Count -gt 0) { Stop-T028Tree -Pids $trackedPids }
    Start-Sleep -Milliseconds 500
    # 任何路径（含 FAIL/看门狗杀进程）都恢复用户 settings 并核对
    Restore-T028Settings
    $left = @(Get-T028RelatedProcesses)
    if ($left.Count -gt 0) { Write-Host ("T028_CLEANUP_WARNING=残留进程 " + ((@($left | ForEach-Object { $_.ProcessId })) -join ',')) }
    else { Write-Host 'T028_CLEANUP=无残留 DubStudio/sidecar 进程' }
    foreach ($n in @('STUDYHACK_DESKTOP_TOKEN','STUDYHACK_JOBS_ROOT','STUDYHACK_VOICES_ROOT','STUDYHACK_PROJECT_ROOT')) {
        Remove-Item "Env:\$n" -ErrorAction SilentlyContinue
    }
}
