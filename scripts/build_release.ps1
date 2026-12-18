# Builds release/PlungeRoughing-v<version>.zip for GitHub Releases.
# Requires PowerShell 5+. Does not push to git.

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

function Get-ManifestVersion {
    $manifestPath = Join-Path $Root 'PlungeRoughing.manifest'
    $text = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8
    # Empty-string keys in description break ConvertFrom-Json on some PowerShell builds.
    $match = [regex]::Match($text, '"version"\s*:\s*"([^"]+)"')
    if (-not $match.Success) {
        throw "version is missing in PlungeRoughing.manifest"
    }
    return $match.Groups[1].Value.Trim()
}

function Get-PythonAddinVersion {
    $pyPath = Join-Path $Root 'PlungeRoughing.py'
    $text = Get-Content -LiteralPath $pyPath -Raw -Encoding UTF8
    $match = [regex]::Match($text, "ADDIN_VERSION\s*=\s*['`"]([^'`"]+)['`"]")
    if (-not $match.Success) {
        throw "ADDIN_VERSION was not found in PlungeRoughing.py"
    }
    return $match.Groups[1].Value.Trim()
}

function Get-ChangelogVersion {
    $changelogPath = Join-Path $Root 'CHANGELOG.md'
    $text = Get-Content -LiteralPath $changelogPath -Raw -Encoding UTF8
    $match = [regex]::Match($text, '(?m)^##\s*\[([^\]]+)\]\s*-')
    if (-not $match.Success) {
        throw "Latest changelog heading was not found in CHANGELOG.md"
    }
    return $match.Groups[1].Value.Trim()
}

$manifestVersion = Get-ManifestVersion
$pythonVersion = Get-PythonAddinVersion
$changelogVersion = Get-ChangelogVersion

Write-Host "Manifest : $manifestVersion"
Write-Host "Python   : $pythonVersion"
Write-Host "Changelog: $changelogVersion"

if ($manifestVersion -ne $pythonVersion -or $manifestVersion -ne $changelogVersion) {
    throw "Version mismatch. Align PlungeRoughing.manifest, PlungeRoughing.py ADDIN_VERSION, and CHANGELOG.md."
}

$releaseDir = Join-Path $Root 'release'
$stageDir = Join-Path $releaseDir ("_stage_PlungeRoughing-v{0}" -f $manifestVersion)
$zipPath = Join-Path $releaseDir ("PlungeRoughing-v{0}.zip" -f $manifestVersion)

if (Test-Path -LiteralPath $stageDir) {
    Remove-Item -LiteralPath $stageDir -Recurse -Force
}
New-Item -ItemType Directory -Path $stageDir | Out-Null
if (-not (Test-Path -LiteralPath $releaseDir)) {
    New-Item -ItemType Directory -Path $releaseDir | Out-Null
}
if (Test-Path -LiteralPath $zipPath) {
    Remove-Item -LiteralPath $zipPath -Force
}

$includeFiles = @(
    'PlungeRoughing.py',
    'PlungeRoughing.manifest',
    'plunge_path.py',
    'plunge_path_dump.cps',
    'i18n.py',
    'LICENSE',
    'CHANGELOG.md',
    'README.md',
    'README_ja.md'
)

foreach ($name in $includeFiles) {
    $source = Join-Path $Root $name
    if (-not (Test-Path -LiteralPath $source)) {
        throw "Required file missing: $name"
    }
    Copy-Item -LiteralPath $source -Destination (Join-Path $stageDir $name) -Force
}

$localesSource = Join-Path $Root 'locales'
$localesDest = Join-Path $stageDir 'locales'
New-Item -ItemType Directory -Path $localesDest | Out-Null
Copy-Item -Path (Join-Path $localesSource '*.json') -Destination $localesDest -Force

$iconSource = Join-Path $Root 'resources\PlungeRoughing2D'
$iconDest = Join-Path $stageDir 'resources\PlungeRoughing2D'
New-Item -ItemType Directory -Path $iconDest -Force | Out-Null
Get-ChildItem -LiteralPath $iconSource -File | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $iconDest $_.Name) -Force
}

Compress-Archive -Path (Join-Path $stageDir '*') -DestinationPath $zipPath -Force
Remove-Item -LiteralPath $stageDir -Recurse -Force

Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
try {
    $entries = @($archive.Entries | Where-Object { $_.FullName -and -not $_.FullName.EndsWith('/') -and -not $_.FullName.EndsWith('\') })
    $forbidden = $entries | Where-Object {
        $name = $_.FullName.Replace('\', '/')
        $name -match '(^|/)\.git(/|$)' -or
        $name -match '(^|/)__pycache__(/|$)' -or
        $name -match '(^|/)samples(/|$)' -or
        $name -match '(^|/)scripts(/|$)' -or
        $name -match '(^|/)release(/|$)' -or
        $name -match '\.log$' -or
        $name -match '\.pyc$'
    }
    if ($forbidden) {
        $list = ($forbidden | ForEach-Object { $_.FullName }) -join ', '
        throw "Zip contains excluded paths: $list"
    }
    $size = (Get-Item -LiteralPath $zipPath).Length
    Write-Host ""
    Write-Host ("Created: {0}" -f $zipPath)
    Write-Host ("Files  : {0}" -f $entries.Count)
    Write-Host ("Size   : {0} bytes" -f $size)
    Write-Host "Contents:"
    $entries | Sort-Object FullName | ForEach-Object {
        Write-Host ("  {0}" -f ($_.FullName -replace '\\', '/'))
    }
}
finally {
    $archive.Dispose()
}
