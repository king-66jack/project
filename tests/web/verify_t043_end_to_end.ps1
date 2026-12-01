#requires -Version 5.1
<#
T-043 install end-to-end acceptance -- automated orchestration only.

Card: docs/tasks/T-043-install-e2e-verify.md ("涉及文件" 1, "验收 1").
This script owns *sequencing and exit-code aggregation*; it never re-implements
an assertion.  Each frozen surface keeps its own single-point gate:

  1. tests/web/verify_t038_install_acl.ps1      -> T-038 ACL matrix
  2. tests/web/verify_t039_layout.ps1           -> T-039 runtime\ / models\ layout
  3. tests/web/verify_t040_wizard_step1.ps1     -> T-040 ① read-only + legacy notice
  4. tests/web/verify_t041_brand.ps1            -> T-041 appId / brand / identifiers
  5. tests/web/verify_t042_uninstall_keep.ps1   -> T-042 uninstall retention
  6. tests/server/test_t043_consistency.py      -> cross-card drift gate
  7. npm --prefix web run typecheck             -> web/desktop type regression
  8. npm --prefix web run desktop:build         -> OPT-IN only (-IncludeBuild)

Every executed step is sequential and independent; a failure is recorded against
the owning card and the aggregate exit code is non-zero (no downgrade, no
"count as PASS").  The real 26G first install, ①/③ device checks, 30s smoke,
uninstall/reinstall reuse and coexistence with the legacy
`com.studyhack.desktop` build are MANUAL (Lead) and are listed, never counted.

By default NOTHING is packaged: `desktop:build` rewrites
web/desktop/release, so it only runs with -IncludeBuild.  A fingerprint of the
key build artifacts proves the default path did not repackage anything.

Scratch directories live in %TEMP%\dubstudio-t043-<stamp> and are removed on
success; on failure they are preserved and their path is printed.  Existing
per-card logs under tests/.tmp (t028..t042) are never touched; this script only
writes tests/.tmp/t043.

Exit codes: 0 = every executed step PASS; 1 = at least one FAIL (see the
responsibility map printed at the end).
#>
[CmdletBinding()]
param(
    [switch]$IncludeBuild
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$TestsDir = Join-Path $Repo 'tests'
$LogDir = Join-Path $TestsDir '.tmp\t043'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'verify_end_to_end.log'
Set-Content -LiteralPath $LogFile -Value '' -Encoding UTF8

$Python = Join-Path $Repo 'server\asr\.venv\Scripts\python.exe'
$PsExe = Join-Path $PSHOME 'powershell.exe'

$script:Results = New-Object System.Collections.ArrayList
$script:KeepTemp = $false
$script:TempRoot = $null

function Write-Log([string]$line) {
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Add-Result([string]$id, [string]$card, [string]$status, [string]$evidence) {
    [void]$script:Results.Add([pscustomobject]@{ Id = $id; Card = $card; Status = $status; Evidence = $evidence })
    Write-Log ("{0,-4} {1,-13} {2,-18} {3}" -f $status, $id, $card, $evidence)
    if ($status -eq 'FAIL') { $script:KeepTemp = $true }
}

function Invoke-ChildStep {
    param(
        [string]$Id,
        [string]$Card,
        [string]$RelativePath,
        [string]$What
    )
    $target = Join-Path $TestsDir $RelativePath
    Write-Log ''
    Write-Log ("--- {0} [{1}] {2}" -f $Id, $Card, $RelativePath)
    if (-not (Test-Path -LiteralPath $target)) {
        Add-Result $Id $Card 'FAIL' ("missing script: {0}" -f $target)
        return 1
    }
    $output = & $PsExe -NoProfile -ExecutionPolicy Bypass -File $target 2>&1
    $exitCode = $LASTEXITCODE
    foreach ($line in $output) { Write-Log ('    ' + [string]$line) }
    if ($exitCode -eq 0) {
        Add-Result $Id $Card 'PASS' ("{0}; exit=0" -f $What)
    }
    else {
        Add-Result $Id $Card 'FAIL' ("{0}; exit={1}" -f $What, $exitCode)
    }
    return $exitCode
}

function Invoke-NativeStep {
    param(
        [string]$Id,
        [string]$Card,
        [string]$What,
        [string[]]$Command
    )
    Write-Log ''
    Write-Log ("--- {0} [{1}] {2}" -f $Id, $Card, ($Command -join ' '))
    $exe = $Command[0]
    $arguments = @($Command | Select-Object -Skip 1)
    $output = & $exe @arguments 2>&1
    $exitCode = $LASTEXITCODE
    foreach ($line in $output) { Write-Log ('    ' + [string]$line) }
    if ($exitCode -eq 0) {
        Add-Result $Id $Card 'PASS' ("{0}; exit=0" -f $What)
    }
    else {
        Add-Result $Id $Card 'FAIL' ("{0}; exit={1}" -f $What, $exitCode)
    }
    return $exitCode
}

function Get-ArtifactFingerprint {
    $candidates = New-Object System.Collections.ArrayList
    [void]$candidates.Add((Join-Path $Repo 'web\desktop\build\main.js'))
    [void]$candidates.Add((Join-Path $Repo 'web\desktop\build\runtime.js'))
    [void]$candidates.Add((Join-Path $Repo 'web\desktop\release\win-unpacked\DubStudio.exe'))
    $release = Join-Path $Repo 'web\desktop\release'
    if (Test-Path -LiteralPath $release) {
        $setup = @(Get-ChildItem -LiteralPath $release -Filter 'DubStudio-*-setup.exe' -File -ErrorAction SilentlyContinue)
        foreach ($file in $setup) { [void]$candidates.Add($file.FullName) }
    }
    $parts = @()
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path) {
            $item = Get-Item -LiteralPath $path
            $parts += ('{0}|{1}|{2:o}' -f $item.Name, $item.Length, $item.LastWriteTimeUtc)
        }
        else {
            $parts += ('{0}|absent' -f (Split-Path -Leaf $path))
        }
    }
    return ($parts -join '; ')
}

$fingerprintBefore = Get-ArtifactFingerprint

Push-Location $Repo
try {
    Write-Log '============================================================='
    Write-Log 'T-043 install end-to-end acceptance (automated part)'
    Write-Log ("repo={0}" -f $Repo)
    Write-Log ("includeBuild={0} (default: no packaging)" -f [bool]$IncludeBuild)
    Write-Log ("python={0}" -f $Python)
    Write-Log ("log={0}" -f $LogFile)
    Write-Log '============================================================='

    # Scratch dirs mirror the install layout of the frozen contracts.  No
    # installer runs here, so they stay empty; they prove the orchestration
    # never writes outside tests/.tmp and %TEMP%.
    $script:TempRoot = Join-Path ([IO.Path]::GetTempPath()) ("dubstudio-t043-{0}" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
    $tempInstall = Join-Path $script:TempRoot 'install'
    $tempRuntime = Join-Path $tempInstall 'runtime'
    $tempModels = Join-Path $tempInstall 'models'
    $tempData = Join-Path $script:TempRoot 'data'
    New-Item -ItemType Directory -Path $tempRuntime, $tempModels, $tempData -Force | Out-Null
    Write-Log ("scratch: install={0} data={1} (real installer NOT run)" -f $tempInstall, $tempData)

    # 1-5. Per-card acceptance, executed exactly once, in T-043 contract order.
    [void](Invoke-ChildStep 't038' 'T-038' 'web\verify_t038_install_acl.ps1' 'installer.nsh ACL matrix')
    [void](Invoke-ChildStep 't039' 'T-039' 'web\verify_t039_layout.ps1' 'runtime/models install layout')
    [void](Invoke-ChildStep 't040' 'T-040' 'web\verify_t040_wizard_step1.ps1' 'wizard step 1 read-only + legacy notice')
    [void](Invoke-ChildStep 't041' 'T-041' 'web\verify_t041_brand.ps1' 'appId / brand / identifier baseline')
    [void](Invoke-ChildStep 't042' 'T-042' 'web\verify_t042_uninstall_keep.ps1' 'uninstall keeps runtime/models')

    # 6. Cross-card drift gate (this card's own pytest module).
    if (-not (Test-Path -LiteralPath $Python)) {
        Add-Result 'consistency' 'T-043' 'FAIL' ("missing python: {0}" -f $Python)
    }
    else {
        [void](Invoke-NativeStep 'consistency' 'T-043' 'static consistency across T-038..T-042' `
            @($Python, '-m', 'pytest', '-q', 'tests/server/test_t043_consistency.py'))
    }

    # 7. Web/desktop type regression.  Build is intentionally a separate step.
    $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($null -eq $npm) { $npm = Get-Command npm -ErrorAction SilentlyContinue }
    if ($null -eq $npm) {
        Add-Result 'typecheck' 'T-028/T-041' 'FAIL' 'npm not found on PATH'
    }
    else {
        [void](Invoke-NativeStep 'typecheck' 'T-028/T-041' 'web typecheck (tsc --noEmit)' `
            @($npm.Source, '--prefix', 'web', 'run', 'typecheck'))
    }

    # 8. Packaging is opt-in: it rewrites web/desktop/release and would mask a
    # stale-build problem.  Default path must not package.
    if ($IncludeBuild) {
        if ($null -eq $npm) {
            Add-Result 'build' 'T-035/T-041' 'FAIL' 'npm not found on PATH'
        }
        else {
            [void](Invoke-NativeStep 'build' 'T-035/T-041' 'desktop:build (explicit -IncludeBuild)' `
                @($npm.Source, '--prefix', 'web', 'run', 'desktop:build'))
        }
    }
    else {
        Add-Result 'build' 'T-035/T-041' 'SKIP' 'desktop:build not requested (default); pass -IncludeBuild to package'
    }

    # Default path must be byte/idle: no repackaging behind our back.
    $fingerprintAfter = Get-ArtifactFingerprint
    if ($IncludeBuild) {
        Add-Result 'no-repack' 'T-035/T-041' 'SKIP' 'artifacts may change because -IncludeBuild was requested'
    }
    elseif ($fingerprintAfter -eq $fingerprintBefore) {
        Add-Result 'no-repack' 'T-043' 'PASS' 'default path left build/release artifacts untouched'
    }
    else {
        Add-Result 'no-repack' 'T-043' 'FAIL' 'build artifacts changed without -IncludeBuild'
        Write-Log ("    before: {0}" -f $fingerprintBefore)
        Write-Log ("    after : {0}" -f $fingerprintAfter)
    }

    # ------------------------------------------------------------ MANUAL ----
    Write-Log ''
    Write-Log 'MANUAL (Lead; NOT EXECUTED, never counted as PASS):'
    $manual = @(
        'M1 干净标准用户真实 26G 首装（T-044 constraint 全程生效，失败信息含包名）',
        'M2 ① 真机只读：无 runtime 目录控件、env 忽略提示、旧数据仅只读提示且不迁移',
        'M3 ③ 真实安装到 <安装目录>\runtime、models；标准用户可写、resources\ 拒写',
        'M4 30s 真实 smoke：ASR→翻译→TTS→compress→render 四产物齐全',
        'M5 卸载保留 runtime/models + 重装复用（不重下模型、不重建 venv）',
        'M6 与旧版 com.studyhack.desktop 并存安装/启动互不影响（旧目录字节不变）',
        'M7 标准用户写探针：runtime/models 建删成功；resources\server 写被拒（Access denied）'
    )
    foreach ($line in $manual) { Write-Log ('MANUAL ' + $line) }
    Write-Log 'MANUAL (not counted): packaged Electron run / CDP ①/②/④ / real installer'

    # ------------------------------------------------------------ summary ---
    Write-Log ''
    Write-Log '============================================================='
    Write-Log 'T-043 summary'
    Write-Log '============================================================='
    foreach ($item in $script:Results) {
        Write-Log ("{0,-4} {1,-13} -> {2,-18} {3}" -f $item.Status, $item.Id, $item.Card, $item.Evidence)
    }

    $failed = @($script:Results | Where-Object { $_.Status -eq 'FAIL' })
    if ($failed.Count -gt 0) {
        Write-Log ''
        Write-Log 'RESPONSIBILITY (fail -> owning card):'
        foreach ($item in $failed) {
            Write-Log ("FAIL {0,-13} -> 责任卡 {1} :: {2}" -f $item.Id, $item.Card, $item.Evidence)
        }
        Write-Log ("RESULT=FAIL/BLOCKED ({0} failing step(s)); T-043 is BLOCKED until they pass" -f $failed.Count)
        Write-Log ("SCRATCH PRESERVED: {0}" -f $script:TempRoot)
        exit 1
    }
    $skipped = @($script:Results | Where-Object { $_.Status -eq 'SKIP' })
    Write-Log ''
    Write-Log ("RESULT=PASS (automated steps; {0} manual item(s) NOT EXECUTED; {1} skipped by default)" -f $manual.Count, $skipped.Count)
    exit 0
}
catch {
    $script:KeepTemp = $true
    Write-Log ''
    Write-Log ("ERROR: {0}" -f $_.Exception.Message)
    Write-Log 'RESULT=FAIL/BLOCKED (unexpected orchestration error)'
    Write-Log ("SCRATCH PRESERVED: {0}" -f $script:TempRoot)
    exit 1
}
finally {
    Pop-Location
    if ($null -ne $script:TempRoot -and (Test-Path -LiteralPath $script:TempRoot) -and -not $script:KeepTemp) {
        Remove-Item -LiteralPath $script:TempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
