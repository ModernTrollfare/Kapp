param([string]$MsysBash = "C:\msys64\usr\bin\bash.exe", [string]$FfmpegRef = "n8.1.2")
$ErrorActionPreference = "Stop"
if (-not (Test-Path $MsysBash)) { throw "MSYS2 bash was not found at $MsysBash." }
$env:KAPP_FFMPEG_REF = $FfmpegRef
$env:KAPP_FFMPEG_ROOT = ($PSScriptRoot -replace "\\", "/")
$env:MSYSTEM = "MINGW64"
$env:CHERE_INVOKING = "yes"
& $MsysBash -lc """$env:KAPP_FFMPEG_ROOT/build_ffmpeg_msys2.sh"""
if ($LASTEXITCODE -ne 0) { throw "FFmpeg build failed with exit code $LASTEXITCODE." }
