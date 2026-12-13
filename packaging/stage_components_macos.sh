#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
ffmpeg_bin="${KAPP_FFMPEG_BIN:-$root/packaging/toolchain/macos-arm64/ffmpeg/bin}"
native_stage="$root/packaging/stage/native/mac-arm64"
ytdlp_stage="$root/packaging/stage/components/yt-dlp-macos"

work="$(mktemp -d "${TMPDIR:-/tmp}/kapp-ytdlp.XXXXXX")"
trap 'rm -rf "$work"' EXIT

[[ -x "$ffmpeg_bin/ffmpeg" && -x "$ffmpeg_bin/ffprobe" ]] || {
  echo "Build the pinned macOS FFmpeg toolchain first." >&2
  exit 1
}
mkdir -p "$native_stage"
rm -rf "$ytdlp_stage"
mkdir -p "$ytdlp_stage"
install -m 0755 "$ffmpeg_bin/ffmpeg" "$native_stage/ffmpeg"
install -m 0755 "$ffmpeg_bin/ffprobe" "$native_stage/ffprobe"
install -m 0644 "$(dirname "$ffmpeg_bin")/source-commit.txt" "$native_stage/source-commit.txt"
install -m 0644 "$(dirname "$ffmpeg_bin")/build-configuration.txt" "$native_stage/build-configuration.txt"
install -m 0644 "$(dirname "$ffmpeg_bin")/FFMPEG-LICENSE.txt" "$native_stage/FFMPEG-LICENSE.txt"

release_fields="$(node - "$root/packaging/release-sources.json" <<'NODE'
const input = require(process.argv[2]);
const platform = input.ytdlp.platforms['darwin-arm64'];
console.log([input.ytdlp.version, platform.url, platform.sha256].join('\t'));
NODE
)"
IFS=$'\t' read -r version binary_url expected <<< "$release_fields"
curl -fsSL "$binary_url" -o "$work/yt-dlp_macos.zip"
actual="$(shasum -a 256 "$work/yt-dlp_macos.zip" | awk '{print $1}')"
[[ -n "$expected" && "$actual" == "$expected" ]] || { echo "yt-dlp checksum verification failed." >&2; exit 1; }
ditto -x -k "$work/yt-dlp_macos.zip" "$ytdlp_stage"
[[ -d "$ytdlp_stage/_internal" ]] || { echo "yt-dlp onedir archive is missing _internal." >&2; exit 1; }
chmod 0755 "$ytdlp_stage/yt-dlp_macos"
"$ytdlp_stage/yt-dlp_macos" --version >/dev/null
printf '%s\n' "$version" > "$ytdlp_stage/yt-dlp_macos.version"

echo "Staged arm64 FFmpeg and yt-dlp $version (official macOS onedir build)."
