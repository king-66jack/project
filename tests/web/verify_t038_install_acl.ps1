#requires -Version 5.1
<#
T-038 install-directory ACL acceptance (verify-only, STATIC; no installer is built or run).

Checks docs/tasks/T-038-install-dir-acl.md frozen contract against web/desktop/installer.nsh:
  1. root ACL  : "$INSTDIR" /inheritance:r, Users *S-1-5-32-545=(OI)(CI)(RX),
                 Administrators *S-1-5-32-544=(OI)(CI)(F), SYSTEM *S-1-5-18=(OI)(CI)(F);
                 Users must never get (F).
  2. subtrees  : $INSTDIR\runtime and $INSTDIR\models each get /grant:r
                 "*S-1-5-32-545:(OI)(CI)(M)" plus /T, ordered after the root call.
  3. abort     : each icacls call is followed by Pop $0, "$0 != 0" and
                 Abort "Could not secure the DubStudio installation directory.".
  4. uninstall : no whole-tree /grant:r ...(OI)(CI)(M) on $INSTDIR, no takeown;
                 RMDir /r may never target $INSTDIR itself and is confined to the
                 code-payload subtrees $INSTDIR\resources / $INSTDIR\locales, while
                 no RMDir /r target may fall inside $INSTDIR\runtime or
                 $INSTDIR\models.  Card point 4 only requires "uninstall can delete
                 the code area"; the fate of runtime\ / models\ is T-042's frozen
                 contract 1 (customRemoveFiles = explicit code-only whitelist).
  5. order     : both CreateDirectory lines still precede the root ACL (T-039).
  6. structure : customInstall / customUnInstall are paired with !macroend.

Real install/upgrade/uninstall and write probes need an installer: MANUAL / NOT EXECUTED,
never counted as PASS.

Optional -InstallerPath targets a copy (used by the reverse self-check).
Exit codes: 0 PASS, 1 FAIL. Log: tests/.tmp/t038/verify_install_acl.log.
#>
param(
    [string]$InstallerPath = ''
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Installer = Join-Path $Repo 'web\desktop\installer.nsh'
if ($InstallerPath -ne '') { $Installer = (Resolve-Path -LiteralPath $InstallerPath).Path }

$LogDir = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t038'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'verify_install_acl.log'
Set-Content -LiteralPath $LogFile -Value '' -Encoding UTF8

$failures = New-Object System.Collections.ArrayList

function Add-Check([bool]$ok, [string]$what, [string]$ev) {
    $tag = 'FAIL'
    if ($ok) { $tag = 'PASS' }
    Write-Host "$tag $what :: $ev"
    Add-Content -LiteralPath $LogFile -Value "$tag $what :: $ev" -Encoding UTF8
    if (-not $ok) { [void]$failures.Add($what) }
}

function LineOf([object]$call) {
    if ($null -eq $call) { return 'not found' }
    return ('line ' + ($call.Index + 1))
}

Add-Check (Test-Path -LiteralPath $Installer) 'installer.nsh exists' $Installer
if (-not (Test-Path -LiteralPath $Installer)) {
    Write-Host 'RESULT=FAIL'
    Add-Content -LiteralPath $LogFile -Value 'RESULT=FAIL' -Encoding UTF8
    exit 1
}

$lines = @(Get-Content -LiteralPath $Installer -Encoding UTF8)

function Find-Macro([string]$name) {
    $s = -1
    $e = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $t = $lines[$i].Trim()
        if ($s -lt 0) {
            if ($t -match ('^!macro\s+' + [regex]::Escape($name) + '\s*$')) { $s = $i }
        } elseif ($e -lt 0 -and $t -eq '!macroend') { $e = $i }
    }
    return @($s, $e)
}

$ir = Find-Macro 'customInstall'
$ur = Find-Macro 'customUnInstall'
$iS = $ir[0]; $iE = $ir[1]; $uS = $ur[0]; $uE = $ur[1]

Add-Check ($iS -ge 0 -and $iE -gt $iS -and $uS -ge 0 -and $uE -gt $uS) `
    '6 macro structure: customInstall and customUnInstall paired with !macroend' `
    ("customInstall " + ($iS + 1) + "-" + ($iE + 1) + ", customUnInstall " + ($uS + 1) + "-" + ($uE + 1))
if ($iS -lt 0 -or $iE -le $iS) {
    Write-Host 'RESULT=FAIL'
    Add-Content -LiteralPath $LogFile -Value 'RESULT=FAIL' -Encoding UTF8
    exit 1
}

$calls = @()
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match 'icacls\.exe') { $calls += [pscustomobject]@{ Index = $i; Text = $lines[$i] } }
}
$inst = @($calls | Where-Object { $_.Index -gt $iS -and $_.Index -lt $iE })
$unin = @($calls | Where-Object { $_.Index -gt $uS -and $_.Index -lt $uE })

Add-Check ($inst.Count -eq 3) '0 customInstall issues exactly three icacls calls (root, runtime, models)' `
    ("count=" + $inst.Count + " lines=" + (($inst | ForEach-Object { $_.Index + 1 }) -join ','))

$root = $null; $rt = $null; $md = $null
foreach ($c in $inst) {
    if ($c.Text.Contains('$INSTDIR" /inheritance:r')) { $root = $c }
    if ($c.Text.Contains('"$INSTDIR\runtime" /grant:r')) { $rt = $c }
    if ($c.Text.Contains('"$INSTDIR\models" /grant:r')) { $md = $c }
}

Add-Check ($null -ne $root) '1 root ACL: "$INSTDIR" /inheritance:r' (LineOf $root)
$rootUsersRx = ($null -ne $root -and $root.Text.Contains('*S-1-5-32-545:(OI)(CI)(RX)'))
$rootAdminsF = ($null -ne $root -and $root.Text.Contains('*S-1-5-32-544:(OI)(CI)(F)'))
$rootSystemF = ($null -ne $root -and $root.Text.Contains('*S-1-5-18:(OI)(CI)(F)'))
Add-Check $rootUsersRx '1 root ACL: Users S-1-5-32-545 (OI)(CI)(RX)' (LineOf $root)
Add-Check $rootAdminsF '1 root ACL: Administrators S-1-5-32-544 (OI)(CI)(F)' (LineOf $root)
Add-Check $rootSystemF '1 root ACL: SYSTEM S-1-5-18 (OI)(CI)(F)' (LineOf $root)

$rootUsersF = $false
if ($null -ne $root) {
    $rootUsersF = $root.Text.Contains('*S-1-5-32-545:(OI)(CI)(F)') -or $root.Text.Contains('*S-1-5-32-545:(F)')
}
Add-Check (-not $rootUsersF) '1 root ACL: Users not granted (F)' (LineOf $root)

$usersF = @()
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match 'S-1-5-32-545:[^"]*\(F\)') { $usersF += ($i + 1) }
}
Add-Check ($usersF.Count -eq 0) '1 installer never grants Users (F) on any target' `
    ("offending=" + $(if ($usersF.Count -gt 0) { $usersF -join ',' } else { 'none' }))

Add-Check ($null -ne $rt) '2 runtime: icacls "$INSTDIR\runtime" /grant:r' (LineOf $rt)
Add-Check ($null -ne $md) '2 models: icacls "$INSTDIR\models" /grant:r' (LineOf $md)

$rtOk = ($null -ne $rt -and $rt.Text.Contains('*S-1-5-32-545:(OI)(CI)(M)') -and ($rt.Text -match '/T'))
$mdOk = ($null -ne $md -and $md.Text.Contains('*S-1-5-32-545:(OI)(CI)(M)') -and ($md.Text -match '/T'))
Add-Check $rtOk '2 runtime: Users (OI)(CI)(M) recursive /T' (LineOf $rt)
Add-Check $mdOk '2 models: Users (OI)(CI)(M) recursive /T' (LineOf $md)

$orderOk = ($null -ne $root -and $null -ne $rt -and $null -ne $md -and
            $root.Index -lt $rt.Index -and $rt.Index -lt $md.Index)
Add-Check $orderOk '2 order: root then runtime then models' ((LineOf $root) + ' -> ' + (LineOf $rt) + ' -> ' + (LineOf $md))

$abortText = 'Abort "Could not secure the DubStudio installation directory."'
foreach ($c in $inst) {
    $window = @()
    $limit = [Math]::Min($c.Index + 8, $iE - 1)
    for ($j = $c.Index + 1; $j -le $limit; $j++) { $window += $lines[$j].Trim() }
    $block = $window -join "`n"
    $hasPop = $block -match '(?m)^Pop \$0\s*$'
    $hasCmp = $block -match '\$0\s*!=\s*0'
    $hasAbort = $block.Contains($abortText)
    Add-Check ($hasPop -and $hasCmp -and $hasAbort) ('3 ACL failure guard after ' + (LineOf $c)) `
        ('Pop=' + $hasPop + ' ne0=' + $hasCmp + ' Abort=' + $hasAbort)
}
$installSection = ($lines[$iS..$iE] -join "`n")
$abortCount = ([regex]::Matches($installSection, [regex]::Escape($abortText))).Count
Add-Check ($abortCount -eq 3) '3 customInstall aborts with frozen message exactly three times' ("count=" + $abortCount)

$wholeTree = @()
foreach ($c in $unin) {
    $m = [regex]::Match($c.Text, 'icacls\.exe"\s+"([^"]+)"')
    $target = ''
    if ($m.Success) { $target = $m.Groups[1].Value }
    if ($target -eq '$INSTDIR' -and ($c.Text.Contains('/grant:r') -or $c.Text.Contains('(OI)(CI)(M)'))) {
        $wholeTree += ($c.Index + 1)
    }
}
Add-Check ($wholeTree.Count -eq 0) '4 customUnInstall: no whole-tree /grant:r ...(OI)(CI)(M) on $INSTDIR' `
    ("offending=" + $(if ($wholeTree.Count -gt 0) { $wholeTree -join ',' } else { 'none' }))

# 4) Uninstall deletion scope.  Card point 4 only requires that uninstall can delete
#    the code area; what happens to $INSTDIR\runtime and $INSTDIR\models is decided
#    by T-042 (docs/tasks/T-042-upgrade-uninstall-retention.md frozen contract 1):
#    customRemoveFiles is an explicit whitelist that deletes the code-payload
#    subtrees resources\ and locales\ and never deletes $INSTDIR or the two
#    environment roots.  So the target path is judged, not the mere presence of
#    "RMDir /r":
#      a. no recursive delete of $INSTDIR as a whole;
#      b. recursive deletes only on the code-payload subtrees
#         $INSTDIR\resources / $INSTDIR\locales (and below);
#      c. no recursive delete target may fall inside $INSTDIR\runtime or
#         $INSTDIR\models (T-042 retention policy).
#    NOTE: keep this file ASCII-only; it has no BOM and is read as ANSI by PS 5.1.
$rmdirTargets = @(); $takeown = @()
for ($i = 0; $i -lt $lines.Count; $i++) {
    $m = [regex]::Match($lines[$i], '(?i)\bRMDir\s+(?:(?:/r|/recurse|/rebootok)\s+)+("[^"]*"|\S+)')
    if ($m.Success) {
        $target = $m.Groups[1].Value
        if ($target.Length -ge 2 -and $target.StartsWith('"') -and $target.EndsWith('"')) {
            $target = $target.Substring(1, $target.Length - 2)
        }
        $rmdirTargets += [pscustomobject]@{ Index = $i; Target = $target }
    }
    if ($lines[$i] -match '(?i)\btakeown\b') { $takeown += ($i + 1) }
}

function Normalize-Target([string]$p) {
    $t = ($p -replace '/', '\') -replace '\\+', '\'
    return $t.TrimEnd('\')
}
function Format-Rmdir([object[]]$items) {
    if ($items.Count -eq 0) { return 'none' }
    return (($items | ForEach-Object { 'line ' + ($_.Index + 1) + ': ' + $_.Target }) -join '; ')
}

$wholeTreeRm = @($rmdirTargets | Where-Object { (Normalize-Target $_.Target) -imatch '^\$INSTDIR$' })
Add-Check ($wholeTreeRm.Count -eq 0) '4 no whole-tree RMDir /r "$INSTDIR" (uninstall must not delete the install root)' `
    ('offending=' + (Format-Rmdir $wholeTreeRm))

$keptRm = @($rmdirTargets | Where-Object {
        (Normalize-Target $_.Target) -imatch '(^|\\)(runtime|models)(\\|$)' })
Add-Check ($keptRm.Count -eq 0) '4 no RMDir /r target may fall inside $INSTDIR\runtime or $INSTDIR\models (T-042 keeps them)' `
    ('offending=' + (Format-Rmdir $keptRm))

$allowedRm = @('$INSTDIR\resources', '$INSTDIR\locales')
$strayRm = @()
foreach ($entry in $rmdirTargets) {
    $t = Normalize-Target $entry.Target
    $ok = $false
    foreach ($a in $allowedRm) {
        if ($t -ieq $a -or $t.StartsWith($a + '\', [StringComparison]::OrdinalIgnoreCase)) { $ok = $true }
    }
    if (-not $ok) { $strayRm += $entry }
}
Add-Check ($strayRm.Count -eq 0) '4 recursive deletes limited to the code-payload subtrees ($INSTDIR\resources, $INSTDIR\locales)' `
    ('targets=' + $(if ($rmdirTargets.Count -gt 0) { ($rmdirTargets | ForEach-Object { (Normalize-Target $_.Target) }) -join ', ' } else { 'none' }) +
     '; offending=' + (Format-Rmdir $strayRm))

Add-Check ($takeown.Count -eq 0) '4 no takeown in installer.nsh' `
    ("offending=" + $(if ($takeown.Count -gt 0) { $takeown -join ',' } else { 'none' }))

$dirs = @()
for ($i = $iS; $i -lt $iE; $i++) {
    $t = $lines[$i].Trim()
    if ($t -eq 'CreateDirectory "$INSTDIR\runtime"' -or $t -eq 'CreateDirectory "$INSTDIR\models"') {
        $dirs += [pscustomobject]@{ Index = $i; Name = $t }
    }
}
Add-Check ($dirs.Count -eq 2) '5 customInstall still has two CreateDirectory lines' `
    ("lines=" + (($dirs | ForEach-Object { $_.Index + 1 }) -join ','))
$afterRoot = @($dirs | Where-Object { $null -ne $root -and $_.Index -ge $root.Index })
Add-Check ($dirs.Count -eq 2 -and $afterRoot.Count -eq 0) '5 CreateDirectory precedes the root ACL (T-039 intact)' `
    ('root ' + (LineOf $root) + ', dirs ' + (($dirs | ForEach-Object { $_.Index + 1 }) -join ','))

Write-Host 'MANUAL (not counted): silent install to temp dir + icacls parse (root Users RX, runtime/models M, resources no M/F)'
Write-Host 'MANUAL (not counted): write probes (runtime/models create+delete ok; resources\server denied; app.asar write fails)'
Write-Host 'MANUAL (not counted): overwrite install keeps runtime\probe.txt / models\probe.txt content and M ACL'
Write-Host 'MANUAL (not counted): uninstall exit 0, code area removed, no ACL hang'
Write-Host 'MANUAL (not counted): standard-user first run creates venv and writes models'
Add-Content -LiteralPath $LogFile -Value 'MANUAL: real install/upgrade/uninstall + write probes not executed' -Encoding UTF8

$result = 'PASS'
if ($failures.Count -gt 0) { $result = 'FAIL' }
Write-Host "RESULT=$result"
Add-Content -LiteralPath $LogFile -Value "RESULT=$result" -Encoding UTF8
if ($failures.Count -gt 0) {
    Write-Host 'Failures:'
    foreach ($failure in $failures) { Write-Host (' - ' + $failure) }
    exit 1
}
exit 0
