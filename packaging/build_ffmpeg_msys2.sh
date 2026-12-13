#!/usr/bin/env bash
set -euo pipefail
root="${KAPP_FFMPEG_ROOT:?}"
ref="${KAPP_FFMPEG_REF:?}"
src="$root/toolchain/ffmpeg-src"
prefix="$root/toolchain/ffmpeg"
pacman --noconfirm --needed -S make git diffutils nasm mingw-w64-x86_64-gcc mingw-w64-x86_64-pkgconf
if [[ ! -d "$src/.git" ]]; then git clone --filter=blob:none https://github.com/FFmpeg/FFmpeg.git "$src"; fi
git -C "$src" fetch --tags --force origin
git -C "$src" checkout --detach "$ref"
expected="38b88335f99e76ed89ff3c93f877fdefce736c13"
[[ "$(git -C "$src" rev-parse HEAD)" == "$expected" ]] || { echo "FFmpeg source revision mismatch" >&2; exit 1; }
[[ -z "$(git -C "$src" status --porcelain --untracked-files=no)" ]] || { echo "FFmpeg source has unrecorded changes" >&2; exit 1; }
rm -rf "$prefix"
mkdir -p "$prefix"
pushd "$src"
make distclean >/dev/null 2>&1 || true
./configure \
  --prefix=/ --target-os=mingw32 --arch=x86_64 \
  --extra-ldflags=-static \
  --disable-everything --disable-debug --disable-doc --disable-programs --enable-ffmpeg --enable-ffprobe \
  --disable-gpl --disable-nonfree --disable-autodetect --enable-w32threads \
  --enable-protocol=file,pipe,http,https,tcp,tls --enable-schannel \
  --enable-demuxer=aac,flac,matroska,mov,mp3,mpegts,ogg,pcm_f32le,pcm_s16le,wav \
  --enable-decoder=aac,flac,mp3,opus,pcm_f32le,pcm_s16le,vorbis \
  --enable-encoder=aac,pcm_f32le,pcm_s16le --enable-parser=aac,h264,opus \
  --enable-muxer=mpegts,pcm_f32le,pcm_s16le \
  --enable-filter=aresample --enable-bsf=h264_mp4toannexb --enable-swresample
make -j"$(nproc)"
make install DESTDIR="$prefix"
git rev-parse HEAD > "$prefix/source-commit.txt"
./ffmpeg -hide_banner -version > "$prefix/build-configuration.txt"
cp "$src/COPYING.LGPLv2.1" "$prefix/FFMPEG-LICENSE.txt"
popd
