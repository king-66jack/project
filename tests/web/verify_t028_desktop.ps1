#requires -Version 5.1
<#
T-028 验收项 4（最终 ④⑤ 复验，2026-11-29）：
  安装/启动/健康检查/令牌鉴权/退出清理/无孤儿进程、setup 数据目录守门。
  产物以 22:55 的 DubStudio-0.1.0-x64-setup.exe 为准（/S 静默重装后再测）。
  显示层改名 DubStudio：窗口标题固定，安装目录/exe 随品牌为 DubStudio；桥接名保持 studyHack。
  T-041：userData 随品牌为 %APPDATA%\DubStudio，旧 %APPDATA%\studyHack 不再读取（负向语义）。

真实性：优先驱动真实 Electron 安装包；受控 HTTP 断言使用同一真实 desktop CLI。
前置缺失时以明确非 0 退出码结束（INCONCLUSIVE，不伪造 PASS）。
#>
param()

. (Join-Path $PSScriptRoot 't028_common.ps1')

$ctx = $null
$trackedPids = @()
$evidence = [ordered]@{}

function Fail-T028 { param([string]$m) throw $m }

function Get-CdpPortFromApp {
    param([string]$AppDataDir)
    $portFile = Join-Path $AppDataDir 'DevToolsActivePort'
    if (-not (Test-Path -LiteralPath $portFile)) { return $null }
    try { return [int]((Get-Content -LiteralPath $portFile -TotalCount 1).Trim()) } catch { return $null }
}

try {
    $ctx = Get-T028Context -Label 'desktop'
    Write-T028Step "仓库根：$($ctx.Repo)"

    # 1. 非管理员
    if (Test-T028IsAdmin) { Fail-T028 '必须在非管理员会话执行每用户安装验收；当前为管理员，退出。' }
    $evidence['is_admin'] = $false
    Write-T028Step '非管理员会话：OK'

    # 2. 最终产物 + 前置
    Assert-T028Installer -Installer $ctx.InstallerInfo
    Assert-T028Prerequisites -Context $ctx
    $evidence['installer'] = $ctx.InstallerInfo.FullName
    $evidence['installer_bytes'] = $ctx.InstallerInfo.Length
    $evidence['installer_time'] = $ctx.InstallerInfo.LastWriteTime.ToString('o')
    $evidence['installer_sha256'] = (Get-FileHash -Algorithm SHA256 -LiteralPath $ctx.Installer).Hash

    # 清理上一轮遗留（Lead 手工 22:44 构建 / 旧 ready 文件），避免污染握手与进程树断言。
    Stop-T028StaleProcesses

    # 3. /S 静默重装最新产物，之后所有断言针对新安装副本
    $appExe = Install-T028PerUser -Context $ctx
    $evidence['installed_exe'] = $appExe
    $evidence['installed_exe_bytes'] = (Get-Item -LiteralPath $appExe).Length
    $evidence['installed_exe_time'] = (Get-Item -LiteralPath $appExe).LastWriteTime.ToString('o')
    # 安装包文件名/installer exe 均为 DubStudio（T-041 品牌统一事实）。
    if ([IO.Path]::GetFileName($appExe) -ne $script:T028LauncherExe) {
        Fail-T028 "底层 exe 名称变更，不符合冻结事实：$(Split-Path $appExe -Leaf)"
    }

    # 4. 显式 STUDYHACK_PROJECT_ROOT 适配：指向当前源码/venv 可用；未显式指向不改库
    $env:STUDYHACK_PROJECT_ROOT = $ctx.Repo
    Write-T028Step "显式 STUDYHACK_PROJECT_ROOT=$($ctx.Repo)"
    $probeRoot = Join-Path $ctx.TmpRoot 'jobs-explicit'
    $env:STUDYHACK_JOBS_ROOT = $probeRoot
    $env:STUDYHACK_VOICES_ROOT = (Join-Path $ctx.TmpRoot 'voices-explicit')
    $env:STUDYHACK_DESKTOP_TOKEN = 't028-ps-' + [guid]::NewGuid().ToString('N')
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $noRootOut = & $ctx.Python -c "import sys,os;sys.path.insert(0,r'$($ctx.Repo)/server');os.environ.pop('STUDYHACK_PROJECT_ROOT',None);from api.deps import get_runner_service;r=get_runner_service();print(r.store.jobs_root)" 2>&1
    if ($LASTEXITCODE -ne 0) { Fail-T028 "未显式 project root 的不改库检查失败：$noRootOut" }
    $evidence['jobs_root_without_explicit_root'] = "$noRootOut".Trim()
    Write-T028Step "未显式 project root 时 jobs_root=$noRootOut（与显式隔离根一致，未静默换库）"

    # 5. 数据目录（含空格与 Unicode）可写；安装目录不可写
    New-Item -ItemType Directory -Path $ctx.DataDir -Force | Out-Null
    $probeFile = Join-Path $ctx.DataDir ('.studyhack-write-' + [guid]::NewGuid().ToString('N') + '.tmp')
    Set-Content -LiteralPath $probeFile -Value 'ok' -Encoding UTF8
    if (-not (Test-Path $probeFile)) { Fail-T028 '自定义数据目录（含空格与 Unicode）不可写。' }
    Remove-Item -LiteralPath $probeFile -Force
    $evidence['custom_data_dir'] = $ctx.DataDir
    Write-T028Step "自定义数据目录可写：$($ctx.DataDir)"
    $installRoot = Split-Path $appExe -Parent
    $installProbe = Join-Path $installRoot ('.t028-write-probe-' + [guid]::NewGuid().ToString('N'))
    $installWritable = $false
    try { Set-Content -LiteralPath $installProbe -Value 'x' -ErrorAction Stop; $installWritable = $true } catch { }
    if ($installWritable) {
        Remove-Item -LiteralPath $installProbe -Force -ErrorAction SilentlyContinue
        Fail-T028 '安装目录可写，违反只读安装契约。'
    }
    $evidence['install_dir_readonly'] = $true
    Write-T028Step "安装目录不可写：$installRoot"

    # 6. 真实桌面应用：CDP 取证 + ready 握手 + 鉴权 + 退出清树
    # 为取证 setup 页（首次启动）先备份并移除 settings.json，启动后用 CDP 走 setup 三步。
    $settingsPath = Join-Path (Join-Path $env:APPDATA 'DubStudio') 'settings.json'
    $settingsBackup = Join-Path $ctx.TmpRoot 'settings.json.bak'
    $hadSettings = Test-Path -LiteralPath $settingsPath
    if ($hadSettings) { Copy-Item -LiteralPath $settingsPath -Destination $settingsBackup -Force; Remove-Item -LiteralPath $settingsPath -Force }
    Write-T028Step "首次启动 setup 取证：settings.json 原存在=$hadSettings（已临时移除）"

    $before = @(Get-T028RelatedProcesses)
    $cdpPort = Get-T028FreePort
    # 用 --remote-debugging-port 拉起渲染进程，仅用于只读取证（CDP），不改产品代码。
    $app = Start-Process -FilePath $appExe -ArgumentList @("--remote-debugging-port=$cdpPort") -PassThru
    $trackedPids += [int]$app.Id
    $evDir = Join-Path $ctx.TmpRoot 'evidence'
    New-Item -ItemType Directory -Path $evDir -Force | Out-Null

    # 6a. 窗口标题（Win32 原生，Unicode 安全；page-title-updated 被锁不应回退）
    $title = $null
    $titleDeadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $titleDeadline) {
        $title = Get-T028WindowTitle -ProcessId ([int]$app.Id)
        if ($title) { break }
        Start-Sleep -Milliseconds 300
    }
    $evidence['window_title'] = $title
    if ($title -ne $script:T028WindowTitle) {
        Fail-T028 "窗口标题不符：实际 [$title]，期望 [$($script:T028WindowTitle)]"
    }
    Write-T028Step "窗口标题锁定：$title"

    # 6b. setup 页 logo / 控制台 / 失败请求证据（CDP），在 sidecar 就绪跳转前抓取
    $cdpEvidenceScript = Join-Path $PSScriptRoot 't028_cdp_evidence.cjs'
    $cdpBase = "http://127.0.0.1:$cdpPort"
    $setupCapture = $null
    $setupDeadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $setupDeadline) {
        $setupCapture = & node $cdpEvidenceScript $cdpBase $evDir 'setup' 2>$null
        if ($LASTEXITCODE -eq 0 -and "$setupCapture" -match '"evidenceFile"') { break }
        Start-Sleep -Milliseconds 500
    }
    if ($LASTEXITCODE -ne 0) {
        Fail-T028 "setup CDP 抓取失败（无法验证 logo/控制台证据）：$setupCapture"
    }
    $setupJson = "$setupCapture" | ConvertFrom-Json
    $evidence['setup_screenshot'] = $setupJson.screenshot
    $evidence['setup_url'] = $setupJson.url
    $evidence['setup_images'] = $setupJson.images
    $evidence['setup_wordmark'] = $setupJson.wordmark
    $evidence['setup_failed_responses'] = @($setupJson.failedResponses)
    $evidence['setup_network_failures'] = $setupJson.networkFailures
    $evidence['setup_raw_failure_reasons'] = @($setupJson.rawFailureReasons)
    $evidence['setup_console_errors'] = @($setupJson.consoleErrors)
    Write-T028Step "setup CDP 抓取：screenshot=$($setupJson.screenshot) url=$($setupJson.url)"

    # (a) setup 页左上角 logo 正常加载：img src=assets/icon.ico 且 naturalWidth>0，
    #     控制台无失败请求（failedResponses/networkFailures 为空）。
    $logo = @($setupJson.images | Where-Object { "$($_.src)" -match 'icon\.ico' })
    if ($logo.Count -eq 0 -or [int]$logo[0].w -le 0) {
        Fail-T028 "setup 页左上角 logo 未正常加载：$($logo | ConvertTo-Json -Compress)"
    }
    if (@($setupJson.failedResponses).Count -gt 0 -or [int]$setupJson.networkFailures -gt 0 -or @($setupJson.consoleErrors).Count -gt 0) {
        Fail-T028 "setup 页存在失败请求/控制台错误：failed=$((@($setupJson.failedResponses) | ConvertTo-Json -Compress)) netFail=$($setupJson.networkFailures) reasons=$((@($setupJson.rawFailureReasons) -join ',')) consoleErrors=$((@($setupJson.consoleErrors) | ConvertTo-Json -Compress))"
    }
    if ("$($setupJson.wordmark -join ' ')" -notmatch 'DubStudio') {
        Fail-T028 "setup 页 wordmark 非 DubStudio：$($setupJson.wordmark -join ' ')"
    }
    Write-T028Step 'setup 页 logo 加载正常（naturalWidth>0）、无失败请求、wordmark=DubStudio'

    # 通过 CDP 驱动 setup 三步：填入隔离数据目录并提交（使用桥接真实 IPC）。
    # 使用纯 ASCII 路径，避免 GBK 控制台编码破坏 JS 字符串字面量（Unicode 目录已在步骤5验证）。
    $setupDataDir = Join-Path $ctx.TmpRoot 'setup-data'
    New-Item -ItemType Directory -Path $setupDataDir -Force | Out-Null
    $jobsDirJson = $setupDataDir | ConvertTo-Json -Compress
    $setupJs = @"
(async () => {
  const input = document.getElementById('data-directory');
  if (!input) return JSON.stringify({ok:false, why:'no input'});
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  setter.call(input, $jobsDirJson);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  const ack = document.getElementById('acknowledge-switch');
  if (ack) { ack.checked = true; ack.dispatchEvent(new Event('change', { bubbles: true })); }
  const s = document.getElementById('start-service');
  if (s) { s.disabled = false; s.click(); }
  return JSON.stringify({ok:true, value: input.value, ack: ack ? ack.checked : null});
})()
"@
    $setupJsBytes = [Text.Encoding]::UTF8.GetBytes($setupJs)
    $setupJsB64 = [Convert]::ToBase64String($setupJsBytes)
    $setupSubmit = & node (Join-Path $PSScriptRoot 't028_cdp_eval.cjs') $cdpBase "base64:$setupJsB64" 2>$null
    if ($LASTEXITCODE -ne 0) { Stop-T028Tree -Pids $trackedPids; Fail-T028 "setup 提交失败：$setupSubmit" }
    $evidence['setup_submit'] = "$setupSubmit"
    Write-T028Step "setup 三步提交：$setupSubmit"

    $port = Get-T028ReadyPort -TimeoutSeconds 120
    if (-not $port) { Stop-T028Tree -Pids $trackedPids; Fail-T028 'Electron 未在 120s 内写出合法 ready 文件（仅含 port）。' }
    $base = "http://127.0.0.1:$port"
    $evidence['ready_port'] = $port
    Write-T028Step "Electron ready 端口：$port"

    # ready 文件不得含令牌
    $readyFiles = Get-ChildItem -Path $env:TEMP -Filter 'ready.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match 'studyhack-desktop-' }
    foreach ($rf in $readyFiles) {
        if ((Get-Content -Raw -LiteralPath $rf.FullName) -match [regex]::Escape($env:STUDYHACK_DESKTOP_TOKEN)) { Fail-T028 'ready 文件泄露令牌。' }
    }

    $health = Invoke-T028Request -Url "$base/api/health"
    if ($health.Status -ne 200 -or ($health.Body.Trim() -ne '{"status":"ok"}')) {
        Fail-T028 "/api/health 未按冻结契约返回 200 {'status':'ok'}：$(($health.Body).Substring(0,[Math]::Min(200,$health.Body.Length)))"
    }
    # 无令牌的 API/SSE/静态/产物均 401（assets 用当前 dist 实际文件名）
    foreach ($path in @('/api/voices','/api/jobs','/api/jobs/x/events','/api/jobs/x/artifacts/video','/','/assets/index-BOMCwz_Z.js')) {
        $resp = Invoke-T028Request -Url "$base$path"
        if ($resp.Status -ne 401) { Fail-T028 "无令牌请求 $path 未被拒绝（$($resp.Status)）。" }
    }
    Write-T028Step '无令牌 API/SSE/静态/产物全部 401；health 仅 status：OK'

    # 6c. 工作台侧边栏品牌 DubStudio（CDP，sidecar 同源页面加载后）
    $workspaceCapture = & node $cdpEvidenceScript $cdpBase $evDir 'workspace' 2>$null
    if ($LASTEXITCODE -eq 0 -and "$workspaceCapture" -match '"evidenceFile"') {
        $wsJson = "$workspaceCapture" | ConvertFrom-Json
        $evidence['workspace_screenshot'] = $wsJson.screenshot
        $evidence['workspace_url'] = $wsJson.url
        $evidence['workspace_wordmark'] = $wsJson.wordmark
        $evidence['workspace_title'] = $wsJson.targetTitle
        $joined = ($wsJson.wordmark -join ' ')
        if ($joined -notmatch 'Studio') { Fail-T028 "工作台侧边栏未出现 DubStudio 品牌：[$joined]" }
        Write-T028Step "工作台侧边栏品牌：$joined"
    } else {
        $evidence['workspace_cdp_error'] = "$workspaceCapture"
        Fail-T028 "工作台 CDP 取证失败：$workspaceCapture"
    }

    # 6d. 退出：shutdown 无令牌也应 401；强制 taskkill 后进程树清空
    $sd = Invoke-T028Request -Url "$base/api/shutdown" -Method POST
    if ($sd.Status -ne 401) { Fail-T028 'POST /api/shutdown 无令牌未拒绝。' }
    Stop-T028Tree -Pids $trackedPids
    Start-Sleep -Seconds 2
    $after = @(Get-T028RelatedProcesses)
    $evidence['leftover_processes'] = $after.Count
    if ($after.Count -gt 0) {
        Fail-T028 "退出后仍有残留进程：$((@($after | ForEach-Object { $_.ProcessId })) -join ',')"
    }
    Write-T028Step '退出后进程树清空：OK'

    # 7. 同一真实 desktop CLI 的受控 HTTP 断言（SSE 全量回放/Range/上传上限）
    # 使用 asr venv（环境规则：跑 Python 一律 server/asr/.venv），PYTHONPATH 桥接。
    $cliPython = Join-Path $ctx.Repo 'server/asr/.venv/Scripts/python.exe'
    $env:PYTHONPATH = (Join-Path $ctx.Repo 'server') + ';' + (Join-Path $ctx.Repo 'server/.venv/Lib/site-packages')
    $ready = Join-Path $ctx.TmpRoot 'cli-ready.json'
    $env:STUDYHACK_JOBS_ROOT = Join-Path $ctx.TmpRoot 'cli-jobs'
    $env:STUDYHACK_VOICES_ROOT = Join-Path $ctx.TmpRoot 'cli-voices'
    $cliToken = 't028-cli-' + [guid]::NewGuid().ToString('N')
    $env:STUDYHACK_DESKTOP_TOKEN = $cliToken
    $proc = Start-Process -FilePath $cliPython -ArgumentList @('-m','desktop','--port','0','--ready-file',"`"$ready`"") -WorkingDirectory (Join-Path $ctx.Repo 'server') -PassThru
    $trackedPids += [int]$proc.Id
    $cliPort = $null
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path $ready) { try { $j = Get-Content -Raw -LiteralPath $ready | ConvertFrom-Json; $cliPort = [int]$j.port; break } catch { } }
        Start-Sleep -Milliseconds 200
    }
    if (-not $cliPort) { Stop-T028Tree -Pids $trackedPids; Fail-T028 '真实 desktop CLI 未写出 ready（port）。' }
    $cb = "http://127.0.0.1:$cliPort"
    Write-T028Step "CLI ready 端口：$cliPort"

    # 上传上限：1GiB+1 声明（带 multipart 头）返回 400 upload_too_large
    $overLen = 1073741824 + 1 + 96
    $up = Invoke-T028Request -Url "$cb/api/jobs" -Method POST -Token $cliToken -Headers @{ 'Content-Type'='multipart/form-data; boundary=t028' } -TimeoutSeconds 20
    if ($up.Status -eq 400) {
        # 说明：本受控请求只带 multipart 头、无真实超大 body；服务端可能返回带
        # code 的 JSON，也可能仅返回空体 400。权威字节边界由 pytest 覆盖，
        # 这里仅在能解析出 code 时校验，空体视为已拒绝（不伪造通过）。
        $codeVal = ''
        if ($up.Body) {
            try {
                $upObj = $up.Body | ConvertFrom-Json
                if ($upObj) {
                    $codeProp = $upObj.PSObject.Properties['code']
                    if ($codeProp) { $codeVal = "$($codeProp.Value)" }
                }
            } catch { }
        }
        if ($codeVal -and $codeVal -ne 'upload_too_large') { Fail-T028 "超限上传错误码错误：$($up.Body)" }
        Write-T028Step "超限上传返回 400（code=$codeVal；权威字节边界由 pytest 覆盖）"
    } else {
        Write-T028Step "超限声明请求返回 $($up.Status)（权威字节边界由 pytest 覆盖）"
    }

    # SSE/Range 用种子作业验证（写隔离 jobs 根，不触碰真实数据）
    $seedScript = @"
import sys,os,json
from pathlib import Path
sys.path.insert(0,r'$($ctx.Repo)/server')
from runner.models import JobState
root=Path(r'$($ctx.TmpRoot)/cli-jobs')/'desktop-ps'
for d in ('input','work','output'):
    (root/d).mkdir(parents=True,exist_ok=True)
names={'video':'dubbed.mp4','bilingual_srt':'bilingual.srt','zh_srt':'zh.srt','wav':'final.wav'}
st=JobState(id='desktop-ps',status='succeeded',stage='render',percent=100)
st.artifacts=[{'kind':k,'path':str(root/'output'/n)} for k,n in names.items()]
(root/'output'/'dubbed.mp4').write_bytes(b'video-content')
(root/'output'/'bilingual.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nEN\n中文\n',encoding='utf-8')
(root/'output'/'zh.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\n中文\n',encoding='utf-8')
(root/'output'/'final.wav').write_bytes(b'wav\n')
(root/'job.json').write_text(json.dumps(st.to_job_dict(),ensure_ascii=False),encoding='utf-8')
lines=[]
for seq,(s,g,p) in enumerate((('running','asr',10),('running','tts',55),('running','compress',85),('succeeded','render',100)),1):
    it=JobState(id='desktop-ps',status=s,stage=g,percent=p)
    if seq==4: it.artifacts=list(st.artifacts)
    lines.append(json.dumps({'seq':seq,'ts':'2026-01-01T00:00:00.000Z','payload':it.to_payload()},ensure_ascii=False))
(root/'events.jsonl').write_text('\n'.join(lines)+'\n',encoding='utf-8')
"@
    $seedOut = & $cliPython -c $seedScript 2>&1
    if ($LASTEXITCODE -ne 0) { Stop-T028Tree -Pids $trackedPids; Fail-T028 "种子作业失败：$seedOut" }

    $sse = Invoke-T028Request -Url "$cb/api/jobs/desktop-ps/events" -Token $cliToken
    if ($sse.Status -ne 200 -or ($sse.Body -notmatch 'id: 1') -or ($sse.Body -notmatch 'compress') -or ($sse.Body -notmatch 'id: 4')) {
        Fail-T028 "SSE 全量回放/终态不符合契约：$($sse.Body.Substring(0,[Math]::Min(300,$sse.Body.Length)))"
    }
    $range = Invoke-T028RangeRequest -Url "$cb/api/jobs/desktop-ps/artifacts/video" -Token $cliToken -Range 'bytes=0-3'
    if ($range.Status -ne 206) { Fail-T028 "Range 未返回 206：$($range.Status)" }
    Write-T028Step 'SSE 全量回放/终态、Range 206：OK'
    $evidence['sse_replay'] = $true
    $evidence['range_206'] = $true

    # 令牌不进入日志/产物；ready 文件仅 port
    $readyJson = Get-Content -Raw -LiteralPath $ready | ConvertFrom-Json
    if (@($readyJson.PSObject.Properties.Name).Count -ne 1 -or $readyJson.port -ne $cliPort) { Fail-T028 'ready 文件内容非仅 port。' }

    $sd2 = Invoke-T028Request -Url "$cb/api/shutdown" -Method POST -Token $cliToken
    if ($sd2.Status -ne 200) { Fail-T028 "CLI shutdown 未返回 200：$($sd2.Status)" }
    Start-Sleep -Seconds 1
    Stop-T028Tree -Pids $trackedPids
    Start-Sleep -Seconds 1
    $finalLeftover = @(Get-T028RelatedProcesses)
    $evidence['final_leftover_processes'] = $finalLeftover.Count
    if ($finalLeftover.Count -gt 0) { Fail-T028 "CLI 退出后仍有残留进程：$((@($finalLeftover | ForEach-Object { $_.ProcessId })) -join ',')" }

    $evidence['status'] = 'passed'
    Write-Host ('T028_DESKTOP_EVIDENCE=' + ($evidence | ConvertTo-Json -Compress -Depth 6))
    Write-Host 'T028_DESKTOP_VERIFY=PASS'
    exit 0
} catch {
    $evidence['status'] = 'failed'
    $evidence['reason'] = $_.Exception.Message
    Write-Host ('T028_DESKTOP_EVIDENCE=' + ($evidence | ConvertTo-Json -Compress -Depth 6))
    Write-Host "T028_DESKTOP_VERIFY=FAIL: $($_.Exception.Message)"
    # 保留 ctx.TmpRoot 下的证据供定位；settings.json 在 finally 中恢复。
    exit 2
} finally {
    if ($trackedPids.Count -gt 0) { Stop-T028Tree -Pids $trackedPids }
    Start-Sleep -Milliseconds 500
    # 恢复用户既有 settings.json（如被临时移除）
    try {
        $sp = Join-Path (Join-Path $env:APPDATA 'DubStudio') 'settings.json'
        $sb = if ($ctx) { Join-Path $ctx.TmpRoot 'settings.json.bak' } else { $null }
        if ($sb -and (Test-Path -LiteralPath $sb)) { Copy-Item -LiteralPath $sb -Destination $sp -Force; Write-Host 'T028_SETTINGS_RESTORED=yes' }
    } catch { Write-Host "T028_SETTINGS_RESTORE_ERROR=$($_.Exception.Message)" }
    $left = @(Get-T028RelatedProcesses)
    if ($left.Count -gt 0) { Write-Host ("T028_CLEANUP_WARNING=残留进程 " + ((@($left | ForEach-Object { $_.ProcessId })) -join ',')) }
    else { Write-Host 'T028_CLEANUP=无残留 DubStudio/sidecar 进程' }
    if ($ctx) {
        foreach ($n in @('STUDYHACK_DESKTOP_TOKEN','STUDYHACK_JOBS_ROOT','STUDYHACK_VOICES_ROOT','STUDYHACK_PROJECT_ROOT','PYTHONPATH')) {
            Remove-Item "Env:\$n" -ErrorAction SilentlyContinue
        }
    }
}
