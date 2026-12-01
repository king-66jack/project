# T-028 desktop verification helpers (verify-only; writes nothing outside tests/).
# PowerShell 5.1 compatible.  All temporary state lives under tests/.tmp/t028.
#
# 2026-11-29 maintenance + 2026-12-02 T-041 品牌收敛：
#   - Final artifact is web/desktop/release/DubStudio-0.1.0-x64-setup.exe.
#   - Display layer is DubStudio (window title / wizard / shortcut / uninstall name / sidebar wordmark).
#   - T-041: productName/exe/install dir/userData/default data dir 均随品牌为 DubStudio：
#     exe=DubStudio.exe, install dir=%LOCALAPPDATA%\Programs\DubStudio,
#     userData=%APPDATA%\DubStudio，默认数据目录=%USERPROFILE%\DubStudio。
#     旧 %APPDATA%\studyHack 不再读取、不迁移（负向语义：升级用户首次启动重新走向导）。
#   - 冻结内部标识不变：appId=com.dubstudio.desktop、bridge=window.studyHackDesktop、
#     studyhack:* 通道、STUDYHACK_* env、X-StudyHack-Token、studyhack-desktop-* 临时前缀。

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Display-layer facts (tests-only assertions).
$script:T028WindowTitle = 'DubStudio · 中文配音工作台'
$script:T028LauncherExe = 'DubStudio.exe'
$script:T028InstallDirName = 'DubStudio'
$script:T028BridgeName = 'studyHackDesktop'
$script:T028ExpectedInstallerName = 'DubStudio-0.1.0-x64-setup.exe'
$script:T028ExpectedInstallerBytes = 219408892

function Write-T028Step {
    param([string]$Message)
    Write-Host "[T-028] $Message"
}

function Get-T028RepoRoot {
    return (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
}

function Get-T028InstallDir {
    # Discover actual per-user install directory.  NSIS keeps a previously chosen
    # custom directory on silent upgrade; default is %LOCALAPPDATA%\Programs\DubStudio.
    $keys = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -eq 'DubStudio' -or $_.DisplayName -eq 'studyHack' }
    foreach ($key in $keys) {
        $installLocation = $key.PSObject.Properties['InstallLocation']
        $displayIcon = $key.PSObject.Properties['DisplayIcon']
        $uninstallString = $key.PSObject.Properties['UninstallString']
        $iconValue = if ($displayIcon) { "$($displayIcon.Value)" } else { '' }
        $loc = ''
        if ($installLocation) { $loc = "$($installLocation.Value)" }
        foreach ($candidate in @($loc, [IO.Path]::GetDirectoryName($iconValue))) {
            if ($candidate) {
                $exe = Join-Path $candidate $script:T028LauncherExe
                if (Test-Path -LiteralPath $exe) { return (Split-Path -Path $exe -Parent) }
            }
        }
        # UninstallString: "D:\...\Uninstall DubStudio.exe" /currentuser
        $us = if ($uninstallString) { "$($uninstallString.Value)" } else { '' }
        if ($us -match '^"([^"]+)"') {
            $dir = Split-Path -LiteralPath $matches[1] -Parent
            if (Test-Path -LiteralPath (Join-Path $dir $script:T028LauncherExe)) { return $dir }
        }
    }
    return (Join-Path $env:LOCALAPPDATA ('Programs/' + $script:T028InstallDirName))
}

function Get-T028Installer {
    param([string]$Release)
    # Prefer the final DubStudio artifact; fall back to any DubStudio-*-setup.exe.
    # Never fall back to the stale studyHack-*-setup.exe for ④⑤ conclusions.
    $preferred = Join-Path $Release $script:T028ExpectedInstallerName
    if (Test-Path -LiteralPath $preferred) { return (Get-Item -LiteralPath $preferred) }
    $candidates = @(Get-ChildItem -Path $Release -Filter 'DubStudio-*-setup.exe' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending)
    if ($candidates.Count -gt 0) { return $candidates[0] }
    return $null
}

function Assert-T028Installer {
    param($Installer)
    if (-not $Installer) { throw '未找到最终安装包 DubStudio-0.1.0-x64-setup.exe。' }
    if ($Installer.Name -ne $script:T028ExpectedInstallerName) {
        throw "安装包文件名不符：实际 $($Installer.Name)，期望 $($script:T028ExpectedInstallerName)。"
    }
    if ($Installer.Length -ne $script:T028ExpectedInstallerBytes) {
        throw "安装包字节数不符：实际 $($Installer.Length)，期望 $($script:T028ExpectedInstallerBytes)。"
    }
    Write-T028Step "安装包：$($Installer.FullName)  字节=$($Installer.Length)  时间=$($Installer.LastWriteTime.ToString('o'))"
}

function Get-T028Context {
    param([string]$Label = 'verify')
    $repo = Get-T028RepoRoot
    $release = Join-Path $repo 'web/desktop/release'
    $installerInfo = Get-T028Installer -Release $release
    $installer = if ($installerInfo) { $installerInfo.FullName } else { $null }
    $installDir = Get-T028InstallDir
    $appExe = Join-Path $installDir $script:T028LauncherExe
    $tmpRoot = Join-Path $repo ('tests/.tmp/t028/' + $Label + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null
    return @{
        Repo = $repo
        Release = $release
        Installer = $installer
        InstallerInfo = $installerInfo
        InstallDir = $installDir
        AppExe = $(if (Test-Path -LiteralPath $appExe) { $appExe } else { $null })
        Python = Join-Path $repo 'server/.venv/Scripts/python.exe'
        ServerApp = Join-Path $repo 'server/app.py'
        SmokeSource = Join-Path $repo 'workspace/smoke30/input/smoke30.mp4'
        Dist = Join-Path $repo 'web/dist'
        TmpRoot = $tmpRoot
        DataDir = Join-Path $tmpRoot ('数据 目录 with spaces ' + [guid]::NewGuid().ToString('N').Substring(0, 6))
    }
}

# Clean stale desktop/sidecar processes from prior manual runs so ready-handshake
# and process-tree assertions are not polluted.  Only touches DubStudio-related trees.
function Get-T028SidecarProcesses {
    # Only real desktop binaries count.  Do not match the calling shell whose
    # command line may contain these very literals.
    return @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $cl = "$($_.CommandLine)"; $nm = "$($_.Name)"
        ($nm -eq $script:T028LauncherExe) -or
        ($nm -eq 'python.exe' -and ($cl -match 'desktop --port 0' -or $cl -match 'studyhack-desktop-'))
    })
}

function Stop-T028StaleProcesses {
    $victims = @(Get-T028SidecarProcesses | ForEach-Object { [int]$_.ProcessId })
    if ($victims.Count -gt 0) {
        Write-T028Step "清理残留进程：$($victims -join ',')"
        Stop-T028Tree -Pids $victims
        Start-Sleep -Milliseconds 800
    }
    # Remove stale ready files from prior runs.
    Get-ChildItem -Path $env:TEMP -Filter 'ready.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match 'studyhack-desktop-' } |
        ForEach-Object { Remove-Item -LiteralPath $_.DirectoryName -Recurse -Force -ErrorAction SilentlyContinue }
}

# Per-user silent reinstall (/S) of the final artifact.  Non-admin, no elevation.
# NSIS per-user /S installs into %LOCALAPPDATA%\Programs\DubStudio (mapping of
# PROGRAMFILES for oneClick:false/perMachine:false builds).
function Install-T028PerUser {
    param($Context)
    Assert-T028Installer -Installer $Context.InstallerInfo
    Write-T028Step '以 /S 静默重装最终产物（per-user，无管理员）...'
    $proc = Start-Process -FilePath $Context.Installer -ArgumentList '/S' -PassThru -Wait
    $code = $proc.ExitCode
    Write-T028Step "静默安装退出码=$code"
    $exe = Join-Path $Context.InstallDir $script:T028LauncherExe
    if (-not (Test-Path -LiteralPath $exe)) {
        throw "静默安装后未找到 $exe；请检查安装目录。"
    }
    $item = Get-Item -LiteralPath $exe
    Write-T028Step "已安装 exe=$exe 字节=$($item.Length) 时间=$($item.LastWriteTime.ToString('o'))"
    return $exe
}

function Test-T028IsAdmin {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-T028FreePort {
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = [int](($listener.LocalEndpoint).Port)
    $listener.Stop()
    return $port
}

# Read the native top-level window title for a PID (Unicode-safe).
# Returns '' when no visible window exists.  Uses user32 EnumWindows/GetWindowTextW.
function Get-T028WindowTitle {
    param([int]$ProcessId)
    if (-not ('T028Win' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
public class T028Win {
  public delegate bool EnumProc(IntPtr h, IntPtr p);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr p);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr h, StringBuilder s, int c);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  public static string TitleFor(uint target) {
    string found = "";
    EnumWindows((h, p) => {
      uint pid = 0; GetWindowThreadProcessId(h, out pid);
      if (pid == target && IsWindowVisible(h)) {
        var sb = new StringBuilder(1024); GetWindowTextW(h, sb, sb.Capacity);
        if (sb.Length > 0) { found = sb.ToString(); return false; }
      }
      return true;
    }, IntPtr.Zero);
    return found;
  }
}
'@
    }
    return [T028Win]::TitleFor([uint32]$ProcessId)
}

function Get-T028ReadyPort {
    param([string]$TimeoutSeconds = 90, [switch]$RemoveAfterRead)
    $deadline = (Get-Date).AddSeconds([int]$TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $readyFiles = Get-ChildItem -Path $env:TEMP -Filter 'ready.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match 'studyhack-desktop-' }
        foreach ($file in $readyFiles) {
            try {
                $json = Get-Content -Raw -LiteralPath $file.FullName -Encoding UTF8 | ConvertFrom-Json
                $names = @($json.PSObject.Properties.Name)
                if ($names.Count -eq 1 -and $names[0] -eq 'port') {
                    $port = [int]$json.port
                    if ($port -gt 0 -and $port -le 65535) {
                        if ($RemoveAfterRead) { Remove-Item -LiteralPath $file.FullName -Force -ErrorAction SilentlyContinue }
                        return $port
                    }
                }
            } catch { }
        }
        Start-Sleep -Milliseconds 300
    }
    return $null
}

function Invoke-T028Request {
    param(
        [string]$Url, [string]$Method = 'GET', [hashtable]$Headers = @{},
        [string]$Token, [string]$OutFile, [int]$TimeoutSeconds = 30
    )
    $headersLocal = @{}
    foreach ($key in $Headers.Keys) { $headersLocal[$key] = $Headers[$key] }
    if ($Token) { $headersLocal['X-StudyHack-Token'] = $Token }
    $args = @{
        Uri = $Url
        Method = $Method
        Headers = $headersLocal
        TimeoutSec = $TimeoutSeconds
        UseBasicParsing = $true
    }
    if ($OutFile) { $args['OutFile'] = $OutFile }
    try {
        $response = Invoke-WebRequest @args
        return @{ Status = [int]$response.StatusCode; Body = $response.Content; Headers = $response.Headers }
    } catch [System.Net.WebException] {
        $resp = $_.Exception.Response
        if ($resp) {
            $status = [int]$resp.StatusCode
            $reader = New-Object IO.StreamReader($resp.GetResponseStream())
            $body = $reader.ReadToEnd()
            return @{ Status = $status; Body = $body; Headers = @{} }
        }
        throw
    }
}

# PowerShell 5.1's Invoke-WebRequest uses .NET Framework HttpWebRequest, which
# rejects the restricted "Range" header when set through Headers.  Use HttpClient
# for Range requests so the header is sent legitimately (restricted-header
# validation applies only to HttpWebRequest.Headers).
function Invoke-T028RangeRequest {
    param(
        [string]$Url, [string]$Token, [string]$Range,
        [int]$TimeoutSeconds = 30
    )
    $client = $null
    try {
        Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
        $handler = New-Object System.Net.Http.HttpClientHandler
        $handler.AllowAutoRedirect = $true
        $client = New-Object System.Net.Http.HttpClient($handler)
        $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSeconds)
        $req = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Get, $Url)
        [void]$req.Headers.TryAddWithoutValidation('Range', $Range)
        if ($Token) { [void]$req.Headers.TryAddWithoutValidation('X-StudyHack-Token', $Token) }
        $resp = $client.SendAsync($req).GetAwaiter().GetResult()
        $status = [int]$resp.StatusCode
        $body = $resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        $resp.Dispose()
        $req.Dispose()
        return @{ Status = $status; Body = $body }
    } finally {
        if ($client) { $client.Dispose() }
    }
}

# PS 5.1 with EAP=Stop treats any native command's stderr output as a
# terminating error.  CDP helpers print diagnostics to stderr on transient
# failures (e.g. debug port not open yet), which would abort the whole verify.
# Run node with EAP relaxed and capture stdout+stderr as one string.
function Invoke-T028Node {
    param([string]$Script, [string[]]$Arguments)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = @(& node $Script @Arguments 2>&1 | ForEach-Object { "$_" })
        return @{ Exit = $LASTEXITCODE; Text = ($lines -join "`n") }
    } finally {
        $ErrorActionPreference = $prev
    }
}

# Poll the Electron remote-debugging endpoint until it is actually accepting
# connections, before issuing the first CDP request.
function Wait-T028CdpReady {
    param([string]$Base, [int]$TimeoutSeconds = 20)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $v = Invoke-WebRequest -Uri ($Base.TrimEnd('/') + '/json/version') -UseBasicParsing -TimeoutSec 2
            if ([int]$v.StatusCode -eq 200 -and "$($v.Content)" -match 'webSocketDebuggerUrl') { return $true }
        } catch { }
        Start-Sleep -Milliseconds 300
    }
    return $false
}

function Get-T028ProcessIds {
    param([string]$NamePattern)
    return @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match $NamePattern -or $_.CommandLine -match $NamePattern } |
        ForEach-Object { [int]$_.ProcessId })
}

function Stop-T028Tree {
    param([int[]]$Pids)
    foreach ($targetPid in $Pids) {
        if ($targetPid -and $targetPid -gt 0) {
            try {
                $out = & taskkill /T /F /PID $targetPid 2>&1
                if (-not ($out -match '成?功|SUCCESS|没有找到|not found')) {
                    Write-T028Step "taskkill $targetPid : $out"
                }
            } catch { }
        }
    }
}

function Remove-T028Temp {
    param([string]$Path)
    if ($Path -and (Test-Path $Path)) {
        Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Assert-T028Prerequisites {
    param($Context, [switch]$NeedSmoke)
    if (-not $Context.Installer) {
        throw "前置缺失：未找到最终安装包 web/desktop/release/$($script:T028ExpectedInstallerName)。请先运行 npm --prefix web run desktop:build。"
    }
    if (-not (Test-Path $Context.Python)) {
        throw '前置缺失：未找到 server/.venv/Scripts/python.exe。需要显式 STUDYHACK_PROJECT_ROOT 指向含现有 venv 的项目根。'
    }
    if (-not (Test-Path $Context.ServerApp)) {
        throw '前置缺失：未找到 server/app.py，源码项目根不完整。'
    }
    if ($NeedSmoke -and -not (Test-Path $Context.SmokeSource)) {
        throw '前置缺失：未找到 smoke30 源素材 workspace/smoke30/input/smoke30.mp4。'
    }
}

# Snapshot of real desktop/sidecar processes; used for "no leftover" evidence.
function Get-T028RelatedProcesses {
    return @(Get-T028SidecarProcesses | Select-Object ProcessId, ParentProcessId, Name, CreationDate)
}
