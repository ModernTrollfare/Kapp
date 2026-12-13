param()
$ErrorActionPreference = "Stop"

$ManifestPath = Join-Path $PSScriptRoot "windows-prerequisites.json"
$Manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
$Prerequisite = $Manifest.visualCppRedistributableX64
$Stage = Join-Path $PSScriptRoot "stage\prerequisites\windows-x64"
$Destination = Join-Path $Stage $Prerequisite.fileName
$Download = "$Destination.download"

New-Item -ItemType Directory -Path $Stage -Force | Out-Null
if (Test-Path -LiteralPath $Destination) {
    $ExistingHash = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ExistingHash -eq $Prerequisite.sha256) {
        Write-Host "Visual C++ Redistributable $($Prerequisite.version) is already staged."
        exit 0
    }
    Remove-Item -LiteralPath $Destination -Force
}

try {
    Invoke-WebRequest -UseBasicParsing -Uri $Prerequisite.url -OutFile $Download
    $ActualHash = (Get-FileHash -LiteralPath $Download -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ActualHash -ne $Prerequisite.sha256) {
        throw "Visual C++ Redistributable checksum mismatch. The Microsoft permalink may have been updated; review and repin it deliberately."
    }
    $Signature = Get-AuthenticodeSignature -LiteralPath $Download
    if ($Signature.Status -ne "Valid" -or $Signature.SignerCertificate.Subject -notmatch "Microsoft Corporation") {
        throw "Visual C++ Redistributable does not have a valid Microsoft Authenticode signature."
    }
    $Version = (Get-Item -LiteralPath $Download).VersionInfo.FileVersion
    if ($Version -ne $Prerequisite.version) {
        throw "Visual C++ Redistributable version mismatch: expected $($Prerequisite.version), received $Version."
    }
    Move-Item -LiteralPath $Download -Destination $Destination -Force
} finally {
    Remove-Item -LiteralPath $Download -Force -ErrorAction SilentlyContinue
}

Write-Host "Staged Microsoft Visual C++ Redistributable $($Prerequisite.version)."
