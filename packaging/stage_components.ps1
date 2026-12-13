param([string]$FfmpegBin = "$PSScriptRoot\toolchain\ffmpeg\bin")
$ErrorActionPreference = "Stop"
$Inputs = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'release-sources.json') | ConvertFrom-Json
$Pinned = $Inputs.ytdlp.platforms.'win32-x64'
$NativeStage = Join-Path $PSScriptRoot 'stage\native\win-x64'
$YtDlpStage = Join-Path $PSScriptRoot 'stage\components\yt-dlp'
$Metadata = Split-Path -Parent $FfmpegBin
if ((Get-Content -Raw -LiteralPath (Join-Path $Metadata 'source-commit.txt')).Trim() -ne $Inputs.ffmpeg.revision) { throw 'FFmpeg revision does not match the release source lock.' }
New-Item -ItemType Directory -Path $NativeStage,$YtDlpStage -Force | Out-Null
foreach ($Name in @('ffmpeg.exe','ffprobe.exe')) { Copy-Item -LiteralPath (Join-Path $FfmpegBin $Name) -Destination $NativeStage -Force }
foreach ($Name in @('source-commit.txt','build-configuration.txt','FFMPEG-LICENSE.txt')) { Copy-Item -LiteralPath (Join-Path $Metadata $Name) -Destination $NativeStage -Force }
$Destination = Join-Path $YtDlpStage 'yt-dlp.exe'
if (-not (Test-Path -LiteralPath $Destination) -or (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash -ne $Pinned.sha256) {
    $Download = "$Destination.download"
    Invoke-WebRequest -UseBasicParsing -Uri $Pinned.url -OutFile $Download
    if ((Get-FileHash -LiteralPath $Download -Algorithm SHA256).Hash -ne $Pinned.sha256) { throw 'yt-dlp checksum mismatch.' }
    Move-Item -LiteralPath $Download -Destination $Destination -Force
}
$Version = (& $Destination --version | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $Version -ne $Inputs.ytdlp.version) { throw 'yt-dlp version mismatch.' }
Write-Host "Staged FFmpeg and pinned yt-dlp $Version with matching source metadata."
