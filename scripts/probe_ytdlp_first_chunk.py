"""Measure the first stdout chunks emitted by yt-dlp for a selected format."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karaoke_app.source_resolver import build_ytdlp_stdout_command, load_ytdlp_json


def main() -> None:
    args = parse_args()
    resolve_started = time.perf_counter()
    data = load_ytdlp_json(args.url, yt_dlp_path=args.yt_dlp)
    resolve_ms = (time.perf_counter() - resolve_started) * 1000.0
    if not has_format(data, args.format_id):
        raise RuntimeError(f"Format {args.format_id} was not found.")

    command = build_ytdlp_stdout_command(
        args.url,
        args.format_id,
        yt_dlp_path=args.yt_dlp,
        use_ffmpeg_downloader=args.ytdlp_downloader_ffmpeg,
    )
    if args.ytdlp_buffer_size:
        command[1:1] = ["--buffer-size", args.ytdlp_buffer_size]
    if args.ytdlp_no_resize_buffer:
        command[1:1] = ["--no-resize-buffer"]
    if args.ytdlp_http_chunk_size:
        command[1:1] = ["--http-chunk-size", args.ytdlp_http_chunk_size]
    started = time.perf_counter()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    chunks: list[dict[str, float | int]] = []
    total_bytes = 0
    try:
        if process.stdout is None:
            raise RuntimeError("yt-dlp stdout was not available.")
        while len(chunks) < args.chunks and total_bytes < args.max_bytes:
            data_bytes = process.stdout.read(args.read_size)
            now = time.perf_counter()
            if not data_bytes:
                break
            total_bytes += len(data_bytes)
            chunks.append(
                {
                    "index": len(chunks),
                    "bytes": len(data_bytes),
                    "elapsedMs": (now - started) * 1000.0,
                    "totalBytes": total_bytes,
                }
            )
    finally:
        if process.poll() is None:
            process.kill()
        if process.stdout is not None:
            process.stdout.close()
        stderr = process.stderr.read().decode("utf-8", errors="replace").strip() if process.stderr else ""
        if process.stderr is not None:
            process.stderr.close()

    print(
        json.dumps(
            {
                "url": args.url,
                "formatId": args.format_id,
                "resolveLatencyMs": resolve_ms,
                "readSize": args.read_size,
                "ytdlpBufferSize": args.ytdlp_buffer_size,
                "ytdlpNoResizeBuffer": args.ytdlp_no_resize_buffer,
                "ytdlpHttpChunkSize": args.ytdlp_http_chunk_size,
                "chunks": chunks,
                "stderr": stderr[-1000:],
            },
            indent=2,
        )
    )


def has_format(data: dict, format_id: str) -> bool:
    formats = data.get("formats")
    if not isinstance(formats, list):
        return False
    return any(isinstance(item, dict) and str(item.get("format_id")) == format_id for item in formats)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Measure yt-dlp first stdout chunks.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--format-id", default="136")
    parser.add_argument("--ytdlp-downloader-ffmpeg", action="store_true")
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--ytdlp-buffer-size", default=None)
    parser.add_argument("--ytdlp-no-resize-buffer", action="store_true")
    parser.add_argument("--ytdlp-http-chunk-size", default=None)
    parser.add_argument("--read-size", type=int, default=64 * 1024)
    parser.add_argument("--chunks", type=int, default=8)
    parser.add_argument("--max-bytes", type=int, default=1024 * 1024)
    return parser.parse_args()


if __name__ == "__main__":
    main()
