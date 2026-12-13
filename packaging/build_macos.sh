#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

[[ "$(uname -s)" == "Darwin" && "$(uname -m)" == "arm64" ]] || {
  echo "Kapp Mac v1 must be built on Apple Silicon macOS." >&2
  exit 1
}
mac_major="$(sw_vers -productVersion | cut -d. -f1)"
(( mac_major >= 13 )) || { echo "macOS 13 or newer is required." >&2; exit 1; }
xcode-select -p >/dev/null
for command in node npm curl git make clang codesign ditto sips iconutil file otool shasum; do
  command -v "$command" >/dev/null || { echo "Missing required tool: $command" >&2; exit 1; }
done
node_major="$(node -p 'process.versions.node.split(".")[0]')"
(( node_major >= 22 )) || { echo "Node.js 22 or newer is required." >&2; exit 1; }

grep -q 'onnxruntime-1.23.2-cp312-cp312-macosx_13_0_arm64.whl' packaging/locks/runtime-osx-arm64.pip.lock
grep -q 'sha256:b8f029a6b98d3cf5be564d52802bb50a8489ab73409fa9db0bf583eabb7c2321' packaging/locks/runtime-osx-arm64.pip.lock
if grep -Eq '\.(tar\.gz|zip)([[:space:]]|$)' packaging/locks/runtime-osx-arm64.pip.lock; then
  echo "The macOS runtime lock contains a source distribution; tester provisioning must use wheels only." >&2
  exit 1
fi

npm ci
bash packaging/generate_macos_icon.sh
bash packaging/build_ffmpeg_macos.sh
bash packaging/stage_components_macos.sh
bash packaging/verify_macos_stage.sh
npm run build
rm -rf dist/mac-arm64
npm run package:mac:dir

app_path="$root/dist/mac-arm64/Kapp.app"
[[ -d "$app_path" ]] || { echo "Electron did not produce $app_path." >&2; exit 1; }
node packaging/release_compliance.cjs sign-macos darwin-arm64 "$app_path"

version="$(node -p 'require("./package.json").version')"
artifact="$root/dist/Kapp-${version}-macOS-arm64.zip"
rm -f "$artifact" "$artifact.sha256"
ditto -c -k --sequesterRsrc --keepParent "$app_path" "$artifact"
shasum -a 256 "$artifact" > "$artifact.sha256"
du -h "$artifact"
echo "Built ad-hoc-signed Mac artifact: $artifact"
