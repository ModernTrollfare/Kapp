param(
    [string]$Version = "20260611",
    [string]$ReleaseTag = "2026-06-11",
    [string]$InstallRoot = "C:\msys64"
)

$ErrorActionPreference = "Stop"
if (Test-Path (Join-Path $InstallRoot "usr\bin\bash.exe")) {
    Write-Host "MSYS2 already available at $InstallRoot."
    exit 0
}

$Name = "msys2-x86_64-$Version.exe"
$BaseUrl = "https://github.com/msys2/msys2-installer/releases/download/$ReleaseTag"
$Installer = Join-Path $env:TEMP $Name
$ChecksumFile = "$Installer.sha256"
Invoke-WebRequest -UseBasicParsing "$BaseUrl/$Name" -OutFile $Installer
Invoke-WebRequest -UseBasicParsing "$BaseUrl/$Name.sha256" -OutFile $ChecksumFile
$Expected = ((Get-Content $ChecksumFile -Raw).Trim() -split "\s+")[0].ToLowerInvariant()
$Actual = (Get-FileHash -Algorithm SHA256 $Installer).Hash.ToLowerInvariant()
if ($Actual -ne $Expected) { throw "MSYS2 installer checksum mismatch." }

& $Installer in --confirm-command --accept-messages --root ($InstallRoot -replace "\\", "/")
if ($LASTEXITCODE -ne 0) { throw "MSYS2 installer failed with exit code $LASTEXITCODE." }
if (-not (Test-Path (Join-Path $InstallRoot "usr\bin\bash.exe"))) {
    throw "MSYS2 installation did not create the expected bash executable."
}
Write-Host "Installed verified MSYS2 $Version at $InstallRoot."
