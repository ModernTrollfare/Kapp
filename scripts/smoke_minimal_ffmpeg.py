"""Exercise the in-memory PCM, AAC, MPEG-TS, and ffprobe packaging contract."""

from __future__ import annotations

import argparse
import json
import subprocess


def run(command: list[str], input_bytes: bytes) -> bytes:
    result = subprocess.run(command, input=input_bytes, capture_output=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--ffprobe", required=True)
    args = parser.parse_args()
    float_pcm = bytes(48_000 * 2 * 4)
    transport_stream = run(
        [args.ffmpeg, "-v", "error", "-f", "f32le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
         "-c:a", "aac", "-b:a", "192k", "-f", "mpegts", "pipe:1"],
        float_pcm,
    )
    if not transport_stream or transport_stream[0] != 0x47:
        raise RuntimeError("FFmpeg did not emit an MPEG-TS sync byte.")
    probe = run(
        [args.ffprobe, "-v", "error", "-show_entries", "stream=codec_name", "-of", "json", "pipe:0"],
        transport_stream,
    )
    streams = json.loads(probe).get("streams", [])
    if not streams or streams[0].get("codec_name") != "aac":
        raise RuntimeError("ffprobe did not identify the AAC transport stream.")
    int_pcm = run(
        [args.ffmpeg, "-v", "error", "-f", "f32le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
         "-f", "s16le", "pipe:1"],
        float_pcm,
    )
    if len(int_pcm) != 48_000 * 2 * 2:
        raise RuntimeError("FFmpeg emitted an unexpected s16le payload size.")
    print("Minimal FFmpeg in-memory smoke passed.")


if __name__ == "__main__":
    main()
