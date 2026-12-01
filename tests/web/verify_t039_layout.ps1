#requires -Version 5.1
<#
T-039 install-layout acceptance (verify-only, static; no installer is executed).

Checks frozen contract 2 of docs/tasks/T-039-install-layout-runtime-models.md:
  * web/desktop/installer.nsh creates $INSTDIR\runtime and $INSTDIR\models inside
    !macro customInstall, before the icacls ACL tightening (T-038 owns the ACLs);
  * web/desktop/electron-builder.yml ships no `from: ../models` / `from: ../runtime`
    resource source, no extraResources entry targeting either directory, and no
    *effective* directory-name glob such as `- "!**/models/**"` (that glob once
    dropped the pure-Python package matcha/models and broke dubbing).

Exit codes: 0 PASS, 1 FAIL.  Evidence is written to tests/.tmp/t039/verify_layout.log.
#>
param()

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Installer = Join-Path $Repo 'web\desktop\installer.nsh'
$Builder = Join-Path $Repo 'web\desktop\electron-builder.yml'
$LogDir = Join-Path (Split-Path $PSScriptRoot -Parent) '.tmp\t039'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'verify_layout.log'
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

function Unquote([string]$value) {
    $trimmed = $value.Trim()
    if ($trimmed.Length -ge 2) {
        $first = $trimmed.Substring(0, 1)
        $last = $trimmed.Substring($trimmed.Length - 1, 1)
        if (($first -eq '"' -and $last -eq '"') -or ($first -eq "'" -and $last -eq "'")) {
            return $trimmed.Substring(1, $trimmed.Length - 2)
        }
    }
    return $trimmed
}

function Strip-Comment([string]$line) {
    $hashAt = $line.IndexOf('#')
    if ($hashAt -lt 0) { return $line }
    $prefix = $line.Substring(0, $hashAt)
    $quotes = ([regex]::Matches($prefix, '"')).Count + ([regex]::Matches($prefix, "'")).Count
    if (($quotes % 2) -eq 0) { return $prefix }
    return $line
}

function Test-LayoutSource([string]$value) {
    $normalized = $value.Replace('\', '/').Trim().TrimEnd('/').ToLowerInvariant()
    foreach ($root in @('../models', '../runtime', 'models', 'runtime')) {
        if ($normalized -eq $root) { return $true }
        if ($normalized.StartsWith($root + '/')) { return $true }
    }
    return $false
}

# ------------------------------------------------------------- prerequisites ---

$missing = @()
foreach ($required in @($Installer, $Builder)) {
    if (-not (Test-Path -LiteralPath $required)) { $missing += $required }
}
Add-Check ($missing.Count -eq 0) 'required sources exist' ($(if ($missing.Count -gt 0) { $missing -join '; ' } else { 'installer.nsh + electron-builder.yml' }))
if ($missing.Count -gt 0) {
    Write-Host 'RESULT=FAIL'
    Add-Content -LiteralPath $LogFile -Value 'RESULT=FAIL' -Encoding UTF8
    exit 1
}

# ------------------------------------------------------ installer.nsh layout ---

$installerLines = @(Get-Content -LiteralPath $Installer -Encoding UTF8)
$runtimeNeedle = 'CreateDirectory "$INSTDIR\runtime"'
$modelsNeedle = 'CreateDirectory "$INSTDIR\models"'
$runtimeIndexes = @()
$modelsIndexes = @()
$macroStart = -1
$macroEnd = -1
$icaclsIndex = -1
for ($i = 0; $i -lt $installerLines.Count; $i++) {
    $text = $installerLines[$i].Trim()
    if ($text -eq $runtimeNeedle) { $runtimeIndexes += $i }
    if ($text -eq $modelsNeedle) { $modelsIndexes += $i }
    if ($macroStart -lt 0 -and $text -match '^!macro\s+customInstall\s*$') { $macroStart = $i }
    if ($macroStart -ge 0 -and $macroEnd -lt 0 -and $text -eq '!macroend') { $macroEnd = $i }
    if ($icaclsIndex -lt 0 -and $text -match 'icacls\.exe') { $icaclsIndex = $i }
}

$runtimeLines = @($runtimeIndexes | ForEach-Object { $_ + 1 }) -join ','
$modelsLines = @($modelsIndexes | ForEach-Object { $_ + 1 }) -join ','
Add-Check ($runtimeIndexes.Count -eq 1) 'installer.nsh creates $INSTDIR\runtime exactly once' "line(s)=$runtimeLines"
Add-Check ($modelsIndexes.Count -eq 1) 'installer.nsh creates $INSTDIR\models exactly once' "line(s)=$modelsLines"

$insideMacro = $false
if ($macroStart -ge 0 -and $macroEnd -gt $macroStart -and
    $runtimeIndexes.Count -eq 1 -and $modelsIndexes.Count -eq 1) {
    $insideMacro = ($runtimeIndexes[0] -gt $macroStart -and $runtimeIndexes[0] -lt $macroEnd -and
                    $modelsIndexes[0] -gt $macroStart -and $modelsIndexes[0] -lt $macroEnd)
}
Add-Check $insideMacro 'both CreateDirectory lines live in !macro customInstall' ("customInstall line $($macroStart + 1), !macroend line $($macroEnd + 1)")

$beforeAcl = $false
if ($icaclsIndex -ge 0 -and $runtimeIndexes.Count -eq 1 -and $modelsIndexes.Count -eq 1) {
    $beforeAcl = ($runtimeIndexes[0] -lt $icaclsIndex -and $modelsIndexes[0] -lt $icaclsIndex)
}
Add-Check $beforeAcl 'CreateDirectory lines precede the icacls ACL tightening' ("icacls line $($icaclsIndex + 1)")

# --------------------------------------------------- electron-builder.yml ---

$builderLines = @(Get-Content -LiteralPath $Builder -Encoding UTF8)
$fromValues = New-Object System.Collections.ArrayList
$toValues = New-Object System.Collections.ArrayList
$globOffenders = New-Object System.Collections.ArrayList
foreach ($line in $builderLines) {
    $trimmed = (Strip-Comment $line).Trim()
    if ($trimmed -eq '') { continue }
    $item = $null
    $directive = $trimmed
    if ($trimmed -match '^-\s+(.+)$') {
        $item = Unquote $Matches[1]
        $directive = $item
    }
    if ($directive -match '^from:\s*(.+)$') {
        [void]$fromValues.Add((Unquote $Matches[1]))
        continue
    }
    if ($directive -match '^to:\s*(.+)$') {
        [void]$toValues.Add((Unquote $Matches[1]))
        continue
    }
    if ($null -ne $item) {
        $normalized = $item.TrimStart('!').Trim()
        $segments = @($normalized -split '/')
        $namesLayoutDir = ($segments -contains 'models') -or ($segments -contains 'runtime')
        if ($namesLayoutDir -and $normalized.Contains('*')) {
            [void]$globOffenders.Add($item)
        }
    }
}

Add-Check ($fromValues.Count -gt 0) 'electron-builder.yml parsed (from: entries found)' ("count=$($fromValues.Count)")

$badFrom = @($fromValues | Where-Object { Test-LayoutSource $_ })
Add-Check ($badFrom.Count -eq 0) 'no resource source from ../models or ../runtime' ("offenders=" + ($(if ($badFrom.Count -gt 0) { $badFrom -join '; ' } else { 'none' })))

$badTo = @($toValues | Where-Object { Test-LayoutSource $_ })
Add-Check ($badTo.Count -eq 0) 'no resource target to models/ or runtime/' ("offenders=" + ($(if ($badTo.Count -gt 0) { $badTo -join '; ' } else { 'none' })))

$effectiveGlobs = @($globOffenders)
Add-Check ($effectiveGlobs.Count -eq 0) 'no effective models/runtime directory-name glob in a filter list' ("offenders=" + ($(if ($effectiveGlobs.Count -gt 0) { $effectiveGlobs -join '; ' } else { 'none' })))

# ------------------------------------------------------------------ result ---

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
