#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
native="$root/packaging/stage/native/mac-arm64"
ytdlp="$root/packaging/stage/components/yt-dlp-macos/yt-dlp_macos"
ytdlp_internal="$root/packaging/stage/components/yt-dlp-macos/_internal"
ffmpeg="$native/ffmpeg"
ffprobe="$native/ffprobe"

[[ "$(cat "$native/source-commit.txt")" == "38b88335f99e76ed89ff3c93f877fdefce736c13" ]] || {
  echo "The staged FFmpeg source commit is not the pinned revision." >&2
  exit 1
}
[[ -s "$native/build-configuration.txt" && -s "$native/FFMPEG-LICENSE.txt" ]] || {
  echo "The staged FFmpeg build metadata or license is missing." >&2
  exit 1
}

for executable in "$ffmpeg" "$ffprobe" "$ytdlp"; do
  [[ -x "$executable" ]] || { echo "Missing executable: $executable" >&2; exit 1; }
  file "$executable" | grep -q "arm64" || { echo "$executable is not arm64-capable." >&2; exit 1; }
done
[[ -d "$ytdlp_internal" && -s "$ytdlp_internal/base_library.zip" ]] || {
  echo "The staged yt-dlp component is not the expected onedir distribution." >&2
  exit 1
}

build="$($ffmpeg -hide_banner -version 2>&1)"
if grep -qE -- '--enable-(gpl|nonfree)' <<<"$build"; then
  echo "The staged FFmpeg build enables GPL or nonfree components." >&2
  exit 1
fi
for capability in \
  encoder=aac encoder=pcm_f32le encoder=pcm_s16le muxer=mpegts muxer=f32le muxer=s16le \
  demuxer=f32le demuxer=s16le demuxer=mov demuxer=matroska filter=aresample; do
  capability_output="$("$ffmpeg" -hide_banner -h "$capability" 2>&1)" || {
    echo "FFmpeg lacks $capability." >&2
    exit 1
  }
  if grep -qE 'Unknown (encoder|muxer|demuxer|filter)' <<<"$capability_output"; then
    echo "FFmpeg lacks $capability." >&2
    exit 1
  fi
done
"$ffprobe" -v error -version >/dev/null
"$ytdlp" --version >/dev/null

for executable in "$ffmpeg" "$ffprobe"; do
  if otool -L "$executable" | grep -Eq '/opt/homebrew|/usr/local|packaging/toolchain'; then
    echo "$executable links to a non-system build-machine library." >&2
    exit 1
  fi
done

echo "macOS native stage is arm64, LGPL-compatible, portable, and launchable."
