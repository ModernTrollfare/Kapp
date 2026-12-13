param([string]$OutputDirectory = "$PSScriptRoot\out")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Version = (Get-Content (Join-Path $Root "package.json") -Raw | ConvertFrom-Json).version
$OutputRoot = [IO.Path]::GetFullPath($OutputDirectory)
$StagingParent = Join-Path $OutputRoot "handoff-stage"
$BundleName = "Kapp-macOS-arm64-build-source-$Version"
$StagingRoot = Join-Path $StagingParent $BundleName
$Artifact = Join-Path $OutputRoot "$BundleName.tar.gz"

if (-not $StagingParent.StartsWith(($OutputRoot.TrimEnd("\") + "\"), [StringComparison]::OrdinalIgnoreCase)) {
    throw "The handoff staging directory must remain under the selected output directory."
}
New-Item -ItemType Directory -Path $OutputRoot -Force | Out-Null
Remove-Item -LiteralPath $StagingParent -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Path $StagingRoot -Force | Out-Null

$ExcludedFiles = @(
    "%(title)s [%(id)s].%(ext)s", "assets/app-icon.ico", "packaging/nsis/installer.nsh", "docs/packaging-windows.md",
    "packaging/bootstrap_msys2.ps1", "packaging/build_ffmpeg_msys2.ps1",
    "packaging/build_ffmpeg_msys2.sh", "packaging/build_windows.ps1",
    "packaging/stage_components.ps1", "packaging/stage_windows_prerequisites.ps1",
    "packaging/verify_ffmpeg.ps1", "packaging/windows-prerequisites.json",
    "packaging/write_release_manifest.ps1", "packaging/locks/runtime-win-64.conda.lock",
    "packaging/locks/runtime-win-64.pip.lock", "packaging/locks/conda-win-64.lock.yml"
)
$ExcludedPrefixes = @("artifacts/", "testAsset/", "tools/")
$Files = & git -C $Root ls-files --cached --others --exclude-standard
if ($LASTEXITCODE -ne 0) { throw "git ls-files failed." }
foreach ($Relative in $Files) {
    $Normalized = $Relative.Replace("\", "/")
    if ($ExcludedFiles -contains $Normalized) { continue }
    if ($ExcludedPrefixes | Where-Object { $Normalized.StartsWith($_, [StringComparison]::Ordinal) }) { continue }
    $Source = Join-Path $Root $Relative
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { continue }
    $Destination = Join-Path $StagingRoot $Relative
    New-Item -ItemType Directory -Path (Split-Path -Parent $Destination) -Force | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination
}

foreach ($Required in @(
    "package.json", "package-lock.json", "packaging/build_macos.sh",
    "packaging/locks/runtime-osx-arm64.conda.lock", "packaging/locks/runtime-osx-arm64.pip.lock",
    "docs/building.md", "docs/packaging-macos.md", "LICENSE", "LICENSING.md", "THIRD-PARTY-NOTICES.txt",
    "licenses/UVR-MIT.txt", "packaging/model-manifest.json"
)) {
    if (-not (Test-Path -LiteralPath (Join-Path $StagingRoot $Required))) { throw "Handoff is missing $Required." }
}

Remove-Item -LiteralPath $Artifact -Force -ErrorAction SilentlyContinue
& tar.exe -czf $Artifact -C $StagingParent $BundleName
if ($LASTEXITCODE -ne 0) { throw "tar.exe failed to create the Mac source handoff." }
$Hash = (Get-FileHash -LiteralPath $Artifact -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -LiteralPath "$Artifact.sha256" -Value "$Hash  $([IO.Path]::GetFileName($Artifact))" -Encoding ascii
Remove-Item -LiteralPath $StagingParent -Recurse -Force
Write-Host "Created $Artifact"
Write-Host "SHA256 $Hash"
