#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
ref="${KAPP_FFMPEG_REF:-n8.1.2}"
expected_commit="${KAPP_FFMPEG_COMMIT:-38b88335f99e76ed89ff3c93f877fdefce736c13}"
source_dir="$root/packaging/toolchain/macos-arm64/ffmpeg-src"
prefix="$root/packaging/toolchain/macos-arm64/ffmpeg"

for command in git make clang xcrun; do
  command -v "$command" >/dev/null || { echo "Missing required tool: $command" >&2; exit 1; }
done

mkdir -p "$(dirname "$source_dir")"
if [[ ! -d "$source_dir/.git" ]]; then
  git clone --filter=blob:none https://github.com/FFmpeg/FFmpeg.git "$source_dir"
fi
git -C "$source_dir" fetch --tags --force origin
git -C "$source_dir" checkout --detach "$ref"
actual_commit="$(git -C "$source_dir" rev-parse HEAD)"
if [[ "$actual_commit" != "$expected_commit" ]]; then
  echo "FFmpeg $ref resolved to $actual_commit, expected $expected_commit." >&2
  exit 1
fi

[[ -z "$(git -C "$source_dir" status --porcelain --untracked-files=no)" ]] || { echo "FFmpeg source has unrecorded changes" >&2; exit 1; }
rm -rf "$prefix"
mkdir -p "$prefix"
pushd "$source_dir" >/dev/null
make distclean >/dev/null 2>&1 || true
MACOSX_DEPLOYMENT_TARGET=13.0 ./configure \
  --prefix=/ --target-os=darwin --arch=arm64 --cc=clang \
  --extra-cflags="-arch arm64 -mmacosx-version-min=13.0" \
  --extra-ldflags="-arch arm64 -mmacosx-version-min=13.0" \
  --disable-everything --disable-debug --disable-doc --disable-programs --enable-ffmpeg --enable-ffprobe \
  --disable-gpl --disable-nonfree --disable-autodetect --enable-pthreads --enable-network \
  --enable-protocol=file,pipe,http,https,tcp,tls --enable-securetransport \
  --enable-demuxer=aac,flac,matroska,mov,mp3,mpegts,ogg,pcm_f32le,pcm_s16le,wav \
  --enable-decoder=aac,flac,mp3,opus,pcm_f32le,pcm_s16le,vorbis \
  --enable-encoder=aac,pcm_f32le,pcm_s16le --enable-parser=aac,h264,opus \
  --enable-muxer=mpegts,pcm_f32le,pcm_s16le \
  --enable-filter=aresample --enable-bsf=h264_mp4toannexb --enable-swresample
make -j"$(sysctl -n hw.ncpu)"
make install DESTDIR="$prefix"
printf '%s\n' "$actual_commit" > "$prefix/source-commit.txt"
"$prefix/bin/ffmpeg" -hide_banner -version > "$prefix/build-configuration.txt"
cp "$source_dir/COPYING.LGPLv2.1" "$prefix/FFMPEG-LICENSE.txt"
popd >/dev/null

echo "Built pinned arm64 FFmpeg at $prefix."
