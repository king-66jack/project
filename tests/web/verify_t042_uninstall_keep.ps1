#requires -Version 5.1
<#
T-042 formal acceptance (part 1) -- uninstall keeps runtime\ and models\.

Static assertions only (no installer is executed, nothing is installed).  Card:
docs/tasks/T-042-upgrade-uninstall-retention.md, frozen contract 1 and 3:

  * web/desktop/installer.nsh defines !macro customRemoveFiles and its explicit
    delete list / RMDir /r targets never name $INSTDIR\runtime or
    $INSTDIR\models (the only recursive deletes are resources\ and locales\);
  * no whole-tree `RMDir /r "$INSTDIR"` exists anywhere (default NSIS removal);
  * customUnInstall carries the visible "kept in the install dir / 26G / delete
    manually" notice and the silent path does not pop a MessageBox;
  * the uninstall ACL finish-up (icacls) only touches $INSTDIR, resources\ and
    locales\ -- never runtime\ or models\, and never recurses from the root.

A reverse self-check injects `RMDir /r "$INSTDIR"` into a temp copy of the macro
and requires this same script to FAIL on it; the copy is deleted afterwards.

The real "install -> sentinel -> overwrite install -> uninstall -> reinstall
reuse" flow is NOT executed here and is reported as MANUAL; it never counts as
PASS.  See 验收 1 / 验收 4 in the card (Lead runs it on the ~26G environment).

Exit codes: 0 PASS, 1 FAIL.  Evidence: tests/.tmp/t042/verify_uninstall_keep*.log
#>
param(
    [string]$InstallerPath = '',
    [switch]$NoSelfCheck,
    [string]$Tag = 'main'
)

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if ([string]::IsNullOrWhiteSpace($InstallerPath)) {
    $InstallerPath = Join-Path $Repo 'web\desktop\installer.nsh'
}
$LogDir = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t042'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir ("verify_uninstall_keep-{0}.log" -f $Tag)
Set-Content -LiteralPath $LogFile -Value '' -Encoding UTF8

$failures = New-Object System.Collections.ArrayList

function Add-Check([bool]$ok, [string]$what, [string]$evidence) {
    $tag = 'FAIL'
    if ($ok) { $tag = 'PASS' }
    $line = "$tag $what :: $evidence"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    if (-not $ok) { [void]$failures.Add("$what :: $evidence") }
}

function Add-Manual([string]$what, [string]$evidence) {
    # Explicitly NOT counted as PASS: the real flow was not executed.
    $line = "MANUAL $what :: $evidence"
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

function Normalize-Path([string]$value) {
    return $value.Replace('/', '\').Trim().TrimEnd('\').ToLowerInvariant()
}

function Test-Under([string]$Target, [string]$Root) {
    $t = Normalize-Path $Target
    $r = Normalize-Path $Root
    return ($t -eq $r) -or $t.StartsWith($r + '\')
}

# ------------------------------------------------------------- parsing ------

function Get-Block([string[]]$Lines, [string]$MacroName) {
    $start = -1
    $end = -1
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        $text = $Lines[$i].Trim()
        if ($start -lt 0 -and $text -match ('^!macro\s+' + [regex]::Escape($MacroName) + '\s*$')) {
            $start = $i
            continue
        }
        if ($start -ge 0 -and $text -eq '!macroend') {
            $end = $i
            break
        }
    }
    return @{ Start = $start; End = $end }
}

function Strip-Comments([string[]]$Lines) {
    # Keep 1-based line numbers so evidence stays actionable; drop ';' comments.
    $result = New-Object System.Collections.ArrayList
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        $text = $Lines[$i]
        $semi = $text.IndexOf(';')
        if ($semi -ge 0) { $text = $text.Substring(0, $semi) }
        [void]$result.Add(@{ Line = $i + 1; Text = $text })
    }
    return $result
}

function Get-QuotedPath([string]$Line) {
    $m = [regex]::Match($Line, '"([^"]+)"')
    if ($m.Success) { return $m.Groups[1].Value }
    return $null
}

# --------------------------------------------------------------- checks -----

$installerExists = Test-Path -LiteralPath $InstallerPath
Add-Check $installerExists 'installer.nsh exists' $InstallerPath

if (-not $installerExists) {
    Write-Host 'RESULT=FAIL'
    Add-Content -LiteralPath $LogFile -Value 'RESULT=FAIL' -Encoding UTF8
    exit 1
}

$rawLines = @(Get-Content -LiteralPath $InstallerPath -Encoding UTF8)
$codeLines = Strip-Comments $rawLines

# 1) customRemoveFiles must exist and replace the NSIS default delete block.
$removeBlock = Get-Block $rawLines 'customRemoveFiles'
$hasRemoveMacro = ($removeBlock.Start -ge 0 -and $removeBlock.End -gt $removeBlock.Start)
Add-Check $hasRemoveMacro '!macro customRemoveFiles is defined' (
    $(if ($hasRemoveMacro) { "lines $($removeBlock.Start + 1)-$($removeBlock.End + 1)" } else { 'macro not found' }))
if (-not $hasRemoveMacro) {
    Write-Host 'RESULT=FAIL'
    Add-Content -LiteralPath $LogFile -Value 'RESULT=FAIL' -Encoding UTF8
    exit 1
}

$removeBody = @()
$removeBodyFirstLine = $removeBlock.Start + 2
foreach ($entry in $codeLines) {
    if ($entry.Line -gt $removeBlock.Start -and $entry.Line -lt $removeBlock.End) {
        $removeBody += $entry
    }
}

# 2) no whole-tree removal of $INSTDIR anywhere in the file.
$wholeTree = New-Object System.Collections.ArrayList
foreach ($entry in $codeLines) {
    if ($entry.Text -match 'RMDir\s+(/(r|recurse|rebootok)\s+)*"\$INSTDIR"\s*($|;)') {
        [void]$wholeTree.Add($entry.Line)
    }
    if ($entry.Text -match 'RMDir\s+(/(r|recurse|rebootok)\s+)*"\$INSTDIR\\+"\s*($|;)') {
        [void]$wholeTree.Add($entry.Line)
    }
    if ($entry.Text -match 'Delete\s+(/(rebootok)\s+)*"\$INSTDIR"\s*($|;)') {
        [void]$wholeTree.Add($entry.Line)
    }
}
Add-Check ($wholeTree.Count -eq 0) 'no whole-tree RMDir/Delete of "$INSTDIR"' (
    $(if ($wholeTree.Count -gt 0) { 'found at line(s) ' + (($wholeTree | ForEach-Object { $_ }) -join ',') } else { 'none' }))

# 3) deletion targets inside customRemoveFiles: never runtime\ / models\.
$deleteTargets = New-Object System.Collections.ArrayList
$rmdirTargets = New-Object System.Collections.ArrayList
$wildcardDeletes = New-Object System.Collections.ArrayList
foreach ($entry in $removeBody) {
    if ($entry.Text -match '^\s*Delete\s+') {
        $target = Get-QuotedPath $entry.Text
        if ($target) {
            [void]$deleteTargets.Add(@{ Line = $entry.Line; Target = $target })
            if ($target.Contains('*')) {
                [void]$wildcardDeletes.Add(@{ Line = $entry.Line; Target = $target })
            }
        }
    }
    if ($entry.Text -match '^\s*RMDir\s+') {
        $target = Get-QuotedPath $entry.Text
        if ($target) { [void]$rmdirTargets.Add(@{ Line = $entry.Line; Target = $target }) }
    }
}

Add-Check ($deleteTargets.Count -gt 0) 'customRemoveFiles deletes the code payload explicitly' (
    "Delete line(s)=" + (($deleteTargets | ForEach-Object { $_.Line }) -join ','))

$touchedKept = @()
foreach ($item in @($deleteTargets) + @($rmdirTargets)) {
    if ((Test-Under $item.Target '$INSTDIR\runtime') -or (Test-Under $item.Target '$INSTDIR\models')) {
        $touchedKept += ("line {0}: {1}" -f $item.Line, $item.Target)
    }
}
Add-Check ($touchedKept.Count -eq 0) 'delete list never names $INSTDIR\runtime or $INSTDIR\models' (
    $(if ($touchedKept.Count -gt 0) { $touchedKept -join '; ' } else { "$($deleteTargets.Count) Delete + $($rmdirTargets.Count) RMDir target(s) checked" }))

# 4) the only recursive deletes are the two payload subtrees, exactly.
$rmdirSet = @($rmdirTargets | ForEach-Object { Normalize-Path $_.Target } | Sort-Object -Unique)
$expectedSet = @('$instdir\resources', '$instdir\locales') | Sort-Object -Unique
$rmdirOk = (($rmdirSet -join '|') -eq ($expectedSet -join '|'))
Add-Check $rmdirOk 'RMDir /r targets are exactly resources\ and locales\' (
    $(if ($rmdirSet.Count -gt 0) { $rmdirSet -join ', ' } else { 'no RMDir target found' }))

# 5) wildcard deletes must stay one level deep and extension-scoped
#    ($INSTDIR\*.dll ...): a bare "$INSTDIR\*" / "$INSTDIR\*.*" or a wildcard in a
#    subdirectory is not an explicit list and could take runtime/models with it.
$badWildcards = @()
foreach ($item in $wildcardDeletes) {
    $normalized = Normalize-Path $item.Target
    if ($normalized -eq '$instdir\*' -or $normalized -eq '$instdir\*.*') {
        $badWildcards += ("line {0}: {1} (not extension-scoped)" -f $item.Line, $item.Target)
        continue
    }
    $parent = ''
    $lastSlash = $normalized.LastIndexOf('\')
    if ($lastSlash -ge 0) { $parent = $normalized.Substring(0, $lastSlash) }
    if ($parent -ne (Normalize-Path '$INSTDIR')) {
        $badWildcards += ("line {0}: {1} (wildcard below root)" -f $item.Line, $item.Target)
    }
}
Add-Check ($badWildcards.Count -eq 0 -and $wildcardDeletes.Count -gt 0) 'wildcard deletes are extension-scoped at root only' (
    $(if ($badWildcards.Count -gt 0) { $badWildcards -join '; ' } else { "$($wildcardDeletes.Count) wildcard Delete line(s) checked: " + (($wildcardDeletes | ForEach-Object { $_.Target }) -join ', ') }))

# 6) customUnInstall: visible retention notice, silent path stays silent.
$unBlock = Get-Block $rawLines 'customUnInstall'
$hasUnMacro = ($unBlock.Start -ge 0 -and $unBlock.End -gt $unBlock.Start)
Add-Check $hasUnMacro '!macro customUnInstall is defined' (
    $(if ($hasUnMacro) { "lines $($unBlock.Start + 1)-$($unBlock.End + 1)" } else { 'macro not found' }))

$unBody = @()
if ($hasUnMacro) {
    foreach ($entry in $codeLines) {
        if ($entry.Line -gt $unBlock.Start -and $entry.Line -lt $unBlock.End) { $unBody += $entry }
    }
}
$unText = ($unBody | ForEach-Object { $_.Text }) -join "`n"

$noticeOk = ($unText -match '保留在安装目录') -and ($unText -match '26G') -and ($unText -match '手动删除')
Add-Check $noticeOk 'customUnInstall says runtime/models stay in the install dir (26G, manual delete)' (
    $(if ($noticeOk) { '保留在安装目录 + 26G + 手动删除' } else { 'retention notice incomplete' }))

$messageBoxLines = @($unBody | Where-Object { $_.Text -match '^\s*MessageBox\s+' })
$unguarded = @()
foreach ($box in $messageBoxLines) {
    # Walk back over blank/comment-only lines: the MessageBox must sit inside an
    # IfSilent-guarded block, so an unattended uninstall never blocks on a dialog.
    $guard = $false
    for ($offset = 1; $offset -le 2; $offset++) {
        $index = $box.Line - $offset
        $previous = $unBody | Where-Object { $_.Line -eq $index } | Select-Object -First 1
        if ($null -eq $previous) { continue }
        if ([string]::IsNullOrWhiteSpace($previous.Text)) { continue }
        if ($previous.Text -match '^\s*IfSilent\b') { $guard = $true }
        break
    }
    if (-not $guard) { $unguarded += ("line {0}" -f $box.Line) }
}
Add-Check ($unguarded.Count -eq 0) 'silent uninstall path does not pop a MessageBox' (
    $(if ($unguarded.Count -gt 0) { 'unguarded: ' + ($unguarded -join ',') } else { "$($messageBoxLines.Count) MessageBox line(s), each behind IfSilent" }))

# 7) uninstall ACL finish-up never touches runtime\ or models\.
$aclLines = @($unBody | Where-Object { $_.Text -match 'icacls\.exe' })
Add-Check ($aclLines.Count -gt 0) 'customUnInstall re-grants removal rights on the code area' (
    "icacls line(s)=" + (($aclLines | ForEach-Object { $_.Line }) -join ','))

$aclTargets = @()
$aclBad = @()
foreach ($entry in $aclLines) {
    $matches = [regex]::Matches($entry.Text, '"([^"]+)"')
    if ($matches.Count -lt 2) { $aclBad += ("line {0}: no target path" -f $entry.Line); continue }
    $target = $matches[1].Groups[1].Value
    $aclTargets += $target
    if ((Test-Under $target '$INSTDIR\runtime') -or (Test-Under $target '$INSTDIR\models')) {
        $aclBad += ("line {0}: {1}" -f $entry.Line, $target)
        continue
    }
    $allowed = (Normalize-Path $target) -in @(
        (Normalize-Path '$INSTDIR'),
        (Normalize-Path '$INSTDIR\resources'),
        (Normalize-Path '$INSTDIR\locales')
    )
    if (-not $allowed) { $aclBad += ("line {0}: unexpected target {1}" -f $entry.Line, $target); continue }
    if ((Normalize-Path $target) -eq (Normalize-Path '$INSTDIR') -and $entry.Text -match '/T\b') {
        # a recursive /T from the root would rewrite runtime\ and models\ too
        $aclBad += ("line {0}: recursive /T on the root" -f $entry.Line)
    }
}
Add-Check ($aclBad.Count -eq 0) 'uninstall ACL step leaves runtime\ and models\ untouched' (
    $(if ($aclBad.Count -gt 0) { $aclBad -join '; ' } else { ($aclTargets -join ', ') }))

# 8) no Delete/RMDir of the kept subtrees anywhere else in the file either.
$otherTouches = @()
foreach ($entry in $codeLines) {
    if ($entry.Text -match '^\s*(Delete|RMDir)\s+') {
        $target = Get-QuotedPath $entry.Text
        if ($target -and ((Test-Under $target '$INSTDIR\runtime') -or (Test-Under $target '$INSTDIR\models'))) {
            $otherTouches += ("line {0}: {1}" -f $entry.Line, $target)
        }
    }
}
Add-Check ($otherTouches.Count -eq 0) 'no other Delete/RMDir in installer.nsh targets the kept subtrees' (
    $(if ($otherTouches.Count -gt 0) { $otherTouches -join '; ' } else { 'file-wide scan clean' }))

# ------------------------------------------------------------ result --------
$mainFailures = $failures.Count
$result = 'PASS'
if ($mainFailures -gt 0) { $result = 'FAIL' }

Add-Manual 'install -> sentinel -> overwrite install -> uninstall -> reinstall reuse' (
    'not executed by this static script (Lead runs it on the real ~26G env); not counted as PASS')

Write-Host ''
Write-Host ("Checks: {0} failure(s)" -f $mainFailures)
Write-Host "RESULT=$result"
Add-Content -LiteralPath $LogFile -Value "RESULT=$result" -Encoding UTF8

if ($result -eq 'FAIL') { exit 1 }

# ------------------------------------------------- reverse self-check -------
# A mutation that re-adds the NSIS default whole-tree delete must be reported as
# FAIL by this very script; otherwise the assertions above prove nothing.
if (-not $NoSelfCheck) {
    $mutationDir = Join-Path $LogDir 'mutation'
    New-Item -ItemType Directory -Path $mutationDir -Force | Out-Null
    $mutated = Join-Path $mutationDir 'installer_mutated.nsh'
    try {
        $mutatedLines = New-Object System.Collections.ArrayList
        for ($i = 0; $i -lt $rawLines.Count; $i++) {
            [void]$mutatedLines.Add($rawLines[$i])
            if ($i -eq $removeBlock.Start) {
                [void]$mutatedLines.Add('  RMDir /r "$INSTDIR"')
            }
        }
        Set-Content -LiteralPath $mutated -Value $mutatedLines -Encoding UTF8

        $psExe = Join-Path $PSHOME 'powershell.exe'
        $output = & $psExe -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath `
            -InstallerPath $mutated -NoSelfCheck -Tag 'selfcheck-mutation' 2>&1
        $mutationExit = $LASTEXITCODE
        $mutationFailLines = @($output | Where-Object { $_ -match '^FAIL ' })

        $detected = ($mutationExit -ne 0) -and ($mutationFailLines.Count -gt 0)
        Add-Check $detected 'reverse self-check: injected RMDir /r "$INSTDIR" is rejected' (
            "exit=$mutationExit, FAIL lines=$($mutationFailLines.Count): " + (($mutationFailLines | Select-Object -First 3) -join ' | '))
    }
    finally {
        if (Test-Path -LiteralPath $mutated) { Remove-Item -LiteralPath $mutated -Force }
        if ((Test-Path -LiteralPath $mutationDir) -and
            @(Get-ChildItem -LiteralPath $mutationDir -Force).Count -eq 0) {
            Remove-Item -LiteralPath $mutationDir -Force
        }
        Add-Check (-not (Test-Path -LiteralPath $mutated)) 'reverse self-check temp copy deleted' $mutated
    }

    $finalResult = 'PASS'
    if ($failures.Count -gt 0) { $finalResult = 'FAIL' }
    Write-Host ''
    Write-Host "SELF-CHECK RESULT=$finalResult"
    Add-Content -LiteralPath $LogFile -Value "SELF-CHECK RESULT=$finalResult" -Encoding UTF8
    if ($finalResult -eq 'FAIL') { exit 1 }
}

exit 0
