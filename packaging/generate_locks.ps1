param(
    [string]$Conda = "conda",
    [switch]$RecreateTools
)

$ErrorActionPreference = "Stop"
$ToolsPrefix = Join-Path $PSScriptRoot ".conda-tools"
$ToolsPython = Join-Path $ToolsPrefix "python.exe"
$EnvironmentFile = Join-Path $PSScriptRoot "environment.yml"
$VirtualPackages = Join-Path $PSScriptRoot "virtual-packages.yml"
$LocksDirectory = Join-Path $PSScriptRoot "locks"

function Assert-NativeSuccess([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed with exit code $LASTEXITCODE." }
}

function Split-RenderedLock([string]$RenderedLock, [string]$Platform) {
    # Kapp ships only an MDX ONNX model. diffq is used solely by
    # audio-separator's Demucs implementation and has no osx-arm64 wheel.
    $ExcludedPipPackages = if ($Platform -eq "osx-arm64") { @("diffq") } else { @() }
    $Lines = Get-Content -LiteralPath $RenderedLock
    $CondaLines = @($Lines | Where-Object { -not $_.StartsWith("# pip ") })
    $PipLines = @(
        "# Generated from environment.yml by conda-lock. DO NOT EDIT.",
        "# Installed with pip --no-deps --require-hashes."
    )
    foreach ($Line in $Lines) {
        if (-not $Line.StartsWith("# pip ")) { continue }
        if ($Line -notmatch '^# pip (?<name>\S+) @ (?<url>https://.+)#sha256=(?<hash>[0-9a-fA-F]{64})$') {
            throw "Unsupported pip lock entry: $Line"
        }
        if ($ExcludedPipPackages -contains $Matches.name) { continue }
        $PipLines += "$($Matches.name) @ $($Matches.url) --hash=sha256:$($Matches.hash.ToLowerInvariant())"
    }
    if ($PipLines.Count -eq 2) { throw "The $Platform lock contains no pip packages." }
    $Utf8 = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllLines((Join-Path $LocksDirectory "runtime-$Platform.conda.lock"), $CondaLines, $Utf8)
    [IO.File]::WriteAllLines((Join-Path $LocksDirectory "runtime-$Platform.pip.lock"), $PipLines, $Utf8)
    Remove-Item -LiteralPath $RenderedLock -Force
}

if ($RecreateTools -and (Test-Path $ToolsPrefix)) {
    Remove-Item -LiteralPath $ToolsPrefix -Recurse -Force
}
if (-not (Test-Path $ToolsPython)) {
    & $Conda create --yes --prefix $ToolsPrefix -c conda-forge python=3.12 setuptools=80.9.0 conda-lock=3.0.4
    Assert-NativeSuccess "Packaging tool environment creation"
}

New-Item -ItemType Directory -Path $LocksDirectory -Force | Out-Null
foreach ($Platform in @("win-64", "osx-arm64")) {
    $PlatformLock = Join-Path $LocksDirectory "conda-$Platform.lock.yml"
    if (Test-Path $PlatformLock) { Remove-Item -LiteralPath $PlatformLock -Force }
    & $ToolsPython -m conda_lock lock --conda $Conda --virtual-package-spec $VirtualPackages `
        --platform $Platform --file $EnvironmentFile --lockfile $PlatformLock
    Assert-NativeSuccess "$Platform lock generation"
    $RenderedLock = Join-Path $LocksDirectory "runtime-$Platform.lock"
    & $ToolsPython -m conda_lock render --kind explicit --platform $Platform `
        --filename-template $RenderedLock $PlatformLock
    Assert-NativeSuccess "$Platform explicit lock rendering"
    Split-RenderedLock $RenderedLock $Platform
}
Write-Host "Generated locked runtimes for win-64 and osx-arm64."
