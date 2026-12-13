#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
source_png="$root/assets/app-icon.png"
destination="$root/assets/app-icon.icns"
work="$(mktemp -d "${TMPDIR:-/tmp}/kapp-icon.XXXXXX")"
trap 'rm -rf "$work"' EXIT
iconset="$work/Kapp.iconset"
mkdir -p "$iconset"

for size in 16 32 128 256 512; do
  double=$((size * 2))
  sips -z "$size" "$size" "$source_png" --out "$iconset/icon_${size}x${size}.png" >/dev/null
  sips -z "$double" "$double" "$source_png" --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$iconset" -o "$destination"
echo "Generated $destination."
