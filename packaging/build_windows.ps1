param([switch]$SkipNative)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
foreach ($Required in @("locks\runtime-win-64.conda.lock", "locks\runtime-win-64.pip.lock", "runtime-bootstrap.json", "windows-prerequisites.json")) {
    if (-not (Test-Path (Join-Path $PSScriptRoot $Required))) { throw "Missing packaging input: $Required" }
}
& (Join-Path $PSScriptRoot "stage_windows_prerequisites.ps1")
if (-not $SkipNative) { & (Join-Path $PSScriptRoot "stage_components.ps1") }
& (Join-Path $PSScriptRoot "verify_ffmpeg.ps1")
Push-Location $Root
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw 'Build checks failed.' }
    npm run package:win
    if ($LASTEXITCODE -ne 0) { throw 'Packaging/compliance verification failed.' }
} finally { Pop-Location }
& (Join-Path $PSScriptRoot "write_release_manifest.ps1")
