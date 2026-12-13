param([string]$Ffmpeg = "$PSScriptRoot\stage\native\win-x64\ffmpeg.exe", [string]$Ffprobe = "$PSScriptRoot\stage\native\win-x64\ffprobe.exe")
$ErrorActionPreference = "Stop"
if (-not (Test-Path $Ffmpeg) -or -not (Test-Path $Ffprobe)) { throw "Staged FFmpeg tools are required." }
$Build = (& $Ffmpeg -hide_banner -version 2>&1 | Out-String)
if ($LASTEXITCODE -ne 0) { throw "The staged FFmpeg executable did not start." }
if ($Build -match "--enable-gpl" -or $Build -match "--enable-nonfree") { throw "The staged FFmpeg build enables GPL or nonfree components." }
foreach ($Capability in @(
    @("encoder", "aac"),
    @("encoder", "pcm_f32le"),
    @("encoder", "pcm_s16le"),
    @("muxer", "mpegts"),
    @("muxer", "f32le"),
    @("muxer", "s16le"),
    @("demuxer", "f32le"),
    @("demuxer", "s16le"),
    @("demuxer", "mov"),
    @("demuxer", "matroska"),
    @("filter", "aresample")
)) {
    $CapabilityOutput = (& $Ffmpeg -hide_banner -h "$($Capability[0])=$($Capability[1])" 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0 -or $CapabilityOutput -match "Unknown (encoder|muxer|demuxer|filter)") {
        throw "The staged FFmpeg build lacks $($Capability[0]) $($Capability[1])."
    }
}
& $Ffprobe -v error -version | Out-Null
if ($LASTEXITCODE -ne 0) { throw "The staged ffprobe executable did not start." }
Write-Host "FFmpeg license configuration and required features verified."
