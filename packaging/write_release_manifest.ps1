param([string]$Installer)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Package = Get-Content -LiteralPath (Join-Path $Root "package.json") -Raw | ConvertFrom-Json
if (-not $Installer) { $Installer = Join-Path $Root "dist\Kapp Setup $($Package.version).exe" }
if (-not $Installer -or -not (Test-Path $Installer)) { throw "Kapp installer was not found." }
$Files = @($Installer, (Join-Path $PSScriptRoot "locks\runtime-win-64.conda.lock"), (Join-Path $PSScriptRoot "locks\runtime-win-64.pip.lock"), (Join-Path $PSScriptRoot "runtime-bootstrap.json"), (Join-Path $PSScriptRoot "windows-prerequisites.json"), (Join-Path $PSScriptRoot "stage\prerequisites\windows-x64\vc_redist.x64.exe"), (Join-Path $PSScriptRoot "stage\native\win-x64"), (Join-Path $PSScriptRoot "stage\components\yt-dlp\yt-dlp.exe"), (Join-Path $Root "models\UVR_MDXNET_KARA_2.onnx"), (Join-Path $Root "models\UVR-MDX-NET-Inst_HQ_3.onnx"))
$Files += @((Join-Path $Root "LICENSE"), (Join-Path $Root "LICENSING.md"), (Join-Path $Root "THIRD-PARTY-NOTICES.txt"), (Join-Path $Root "licenses\UVR-MIT.txt"), (Join-Path $PSScriptRoot "model-manifest.json"))
$Compliance = Get-Content -Raw -LiteralPath (Join-Path $Root 'dist\compliance-inspection-win32-x64.json') | ConvertFrom-Json
$SourceArchive = Join-Path $Root ('dist\' + $Compliance.sourceArchive)
if ((Get-FileHash -LiteralPath $SourceArchive -Algorithm SHA256).Hash -ne $Compliance.sourceArchiveSha256) { throw 'Corresponding source archive does not match inspection.' }
$Files += @($SourceArchive, "$SourceArchive.sha256", (Join-Path $Root 'dist\compliance-inspection-win32-x64.json'))
$Entries = foreach ($File in $Files) {
    if (Test-Path $File -PathType Container) {
        $Bytes = (Get-ChildItem -LiteralPath $File -Recurse -File | Measure-Object Length -Sum).Sum
        [ordered]@{name = Split-Path $File -Leaf; path = (Split-Path $File -Leaf); bytes = $Bytes; sha256 = $null}
    } else {
        $Info = Get-Item -LiteralPath $File
        [ordered]@{name = $Info.Name; path = $Info.Name; bytes = $Info.Length; sha256 = (Get-FileHash $Info.FullName -Algorithm SHA256).Hash.ToLowerInvariant()}
    }
}
$Manifest = [ordered]@{product = "Kapp"; version = $Package.version; license = "GPL-3.0-or-later"; modelLicense = "MIT"; modelDistribution = "bundled-unmodified"; sourceArchive = $Compliance.sourceArchive; sourceArchiveSha256 = $Compliance.sourceArchiveSha256; generatedAt = (Get-Date).ToUniversalTime().ToString("o"); totalInstallerBytes = (Get-Item $Installer).Length; withinOneGigabyte = (Get-Item $Installer).Length -le 1GB; components = $Entries}
$ManifestPath = Join-Path (Split-Path $Installer -Parent) "release-manifest.json"
$Manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $ManifestPath -Encoding UTF8
if (-not $Manifest.withinOneGigabyte) { throw "Installer exceeds the accepted 1 GB limit." }
Write-Host "Release manifest: $ManifestPath"
