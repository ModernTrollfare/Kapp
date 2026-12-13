"""Benchmark first video PTS for one resolved video format via direct FFmpeg or yt-dlp pipe."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karaoke_app.ingestion import extend_ffmpeg_http_options
from karaoke_app.source_resolver import build_ytdlp_stdout_command, load_ytdlp_json, normalize_headers


def main() -> None:
    args = parse_args()
    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    ffprobe = args.ffprobe or shutil.which("ffprobe")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg was not found on PATH.")
    if ffprobe is None:
        raise RuntimeError("ffprobe was not found on PATH.")

    resolve_started = time.perf_counter()
    data = load_ytdlp_json(args.url, yt_dlp_path=args.yt_dlp)
    resolved = select_format(data, args.format_id)
    resolve_ms = (time.perf_counter() - resolve_started) * 1000.0

    input_started = time.perf_counter()
    if args.mode == "direct":
        process = start_direct_ffmpeg(ffmpeg, resolved)
        media_fetcher = None
    else:
        process, media_fetcher = start_ytdlp_pipe_ffmpeg(ffmpeg, args, resolved)

    captured = bytearray()
    first_byte_at: float | None = None
    try:
        if process.stdout is None:
            raise RuntimeError("FFmpeg stdout was not available.")
        deadline = time.perf_counter() + args.timeout_seconds
        while len(captured) < args.capture_bytes and time.perf_counter() < deadline:
            chunk = process.stdout.read(188 * 128)
            if not chunk:
                break
            if first_byte_at is None:
                first_byte_at = time.perf_counter()
            captured.extend(chunk)
    finally:
        terminate(process)
        if media_fetcher is not None:
            terminate(media_fetcher)

    if first_byte_at is None:
        stderr = process.stderr.read().decode("utf-8", errors="replace").strip() if process.stderr else ""
        raise RuntimeError(f"No TS bytes emitted. FFmpeg stderr: {stderr}")

    first_packet = probe_first_pts(ffprobe, bytes(captured))
    print(
        json.dumps(
            {
                "url": args.url,
                "mode": args.mode,
                "formatId": args.format_id,
                "format": {
                    "ext": resolved.get("ext"),
                    "vcodec": resolved.get("vcodec"),
                    "acodec": resolved.get("acodec"),
                    "height": resolved.get("height"),
                    "fps": resolved.get("fps"),
                    "protocol": resolved.get("protocol"),
                },
                "resolveLatencyMs": resolve_ms,
                "latencyMs": {
                    "startToFirstByte": (first_byte_at - input_started) * 1000.0,
                },
                "capture": {
                    "bytes": len(captured),
                    "tsSyncPackets": sum(
                        1 for index in range(0, len(captured), 188) if captured[index : index + 1] == b"\x47"
                    ),
                },
                "firstPacket": first_packet,
            },
            indent=2,
        )
    )


def select_format(data: dict[str, Any], format_id: str) -> dict[str, Any]:
    formats = data.get("formats")
    if not isinstance(formats, list):
        raise RuntimeError("yt-dlp did not return a format list.")
    for item in formats:
        if isinstance(item, dict) and str(item.get("format_id")) == format_id:
            if not item.get("url"):
                raise RuntimeError(f"Format {format_id} did not include a direct URL.")
            headers = normalize_headers(data.get("http_headers")) | normalize_headers(item.get("http_headers"))
            return dict(item) | {"_merged_headers": headers}
    raise RuntimeError(f"Format {format_id} was not found.")


def start_direct_ffmpeg(ffmpeg: str, resolved: dict[str, Any]) -> subprocess.Popen[bytes]:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    extend_ffmpeg_http_options(command, resolved.get("_merged_headers"))
    command.extend(["-i", str(resolved["url"]), "-map", "0:v:0", "-c:v", "copy", "-an", "-f", "mpegts", "pipe:1"])
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def start_ytdlp_pipe_ffmpeg(
    ffmpeg: str,
    args: argparse.Namespace,
    resolved: dict[str, Any],
) -> tuple[subprocess.Popen[bytes], subprocess.Popen[bytes]]:
    if not resolved.get("format_id"):
        raise RuntimeError("Resolved format did not include format_id.")
    ytdlp_command = build_ytdlp_stdout_command(
        args.url,
        str(resolved["format_id"]),
        yt_dlp_path=args.yt_dlp,
        use_ffmpeg_downloader=args.ytdlp_downloader_ffmpeg,
    )
    media_fetcher = subprocess.Popen(ytdlp_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if media_fetcher.stdout is None:
        raise RuntimeError("yt-dlp stdout was not available.")
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        "pipe:0",
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
        "-an",
        "-f",
        "mpegts",
        "pipe:1",
    ]
    process = subprocess.Popen(command, stdin=media_fetcher.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    media_fetcher.stdout.close()
    return process, media_fetcher


def probe_first_pts(ffprobe: str, ts_bytes: bytes) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(suffix=".ts", delete=False) as handle:
        path = Path(handle.name)
        handle.write(ts_bytes)
    try:
        process = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "packet=pts_time,dts_time",
                "-of",
                "json",
                str(path),
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or f"ffprobe failed with exit code {process.returncode}")
        data = json.loads(process.stdout)
        packets = data.get("packets") if isinstance(data, dict) else None
        if not isinstance(packets, list) or not packets:
            raise RuntimeError("ffprobe did not return video packets.")
        first = packets[0]
        return {
            "stream": "v:0",
            "ptsTime": float_or_none(first.get("pts_time")),
            "dtsTime": float_or_none(first.get("dts_time")),
        }
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def terminate(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5.0)


def float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark first video PTS for one video format.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--format-id", default="136")
    parser.add_argument("--mode", choices=("direct", "ytdlp-pipe"), required=True)
    parser.add_argument("--ytdlp-downloader-ffmpeg", action="store_true")
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--ffprobe", default=None)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument("--capture-bytes", type=int, default=188 * 512)
    return parser.parse_args()


if __name__ == "__main__":
    main()
