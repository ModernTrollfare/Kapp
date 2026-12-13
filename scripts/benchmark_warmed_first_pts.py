"""Benchmark warmed-model startup latency until first TS packet PTS is observable."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karaoke_app.processing import AudioSeparatorProcessor
from karaoke_app.video_stream_cli import VideoStreamSession, create_arg_parser


def main() -> None:
    args = parse_args()
    ffprobe = args.ffprobe or shutil.which("ffprobe")
    if ffprobe is None:
        raise RuntimeError("ffprobe was not found on PATH.")

    video_args = build_video_args(args)
    processor = AudioSeparatorProcessor(
        models_dir=video_args.models_dir,
        model_name=video_args.model,
        sample_rate=video_args.sample_rate,
    )
    warm_started = time.perf_counter()
    processor.warm_up(video_args.window_seconds)
    warmup_ms = (time.perf_counter() - warm_started) * 1000.0

    session = VideoStreamSession(video_args, processor=processor)
    url_provided_at = time.perf_counter()
    first_byte_at: float | None = None
    enough_bytes_at: float | None = None
    captured = bytearray()
    status: dict[str, Any] = {}
    try:
        session.start()
        stream_url = session.stream_url
        deadline = time.perf_counter() + args.timeout_seconds
        with urllib.request.urlopen(stream_url, timeout=args.timeout_seconds) as response:
            while time.perf_counter() < deadline and len(captured) < args.capture_bytes:
                chunk = response.read(188 * 128)
                if not chunk:
                    break
                if first_byte_at is None:
                    first_byte_at = time.perf_counter()
                captured.extend(chunk)
            enough_bytes_at = time.perf_counter()
        status = session.snapshot()
    finally:
        session.stop(stop_vlc=True)

    if first_byte_at is None:
        raise RuntimeError(f"Stream did not emit bytes. Last status: {status}")
    if not captured:
        raise RuntimeError("No TS bytes captured.")

    probe = probe_first_pts(ffprobe, bytes(captured))
    result = {
        "url": args.url,
        "mediaInputMode": video_args.media_input_mode,
        "warmupMsExcludedFromStartTimer": warmup_ms,
        "latencyMs": {
            "urlProvidedToFirstByte": (first_byte_at - url_provided_at) * 1000.0,
            "urlProvidedToCapturedProbeBytes": (enough_bytes_at - url_provided_at) * 1000.0
            if enough_bytes_at is not None
            else None,
        },
        "capture": {
            "bytes": len(captured),
            "tsSyncPackets": sum(1 for index in range(0, len(captured), 188) if captured[index : index + 1] == b"\x47"),
        },
        "firstPacket": probe,
        "status": {
            "state": status.get("state"),
            "muxerState": status.get("muxer_state"),
            "error": status.get("error"),
            "processedWindows": status.get("processed_windows"),
            "resolveLatencyMs": status.get("resolve_latency_ms"),
            "lyricsStatus": status.get("lyrics_status"),
            "lyricsLookupLatencyMs": status.get("lyrics_lookup_latency_ms"),
            "firstWindowReadyMs": status.get("first_window_ready_ms"),
            "firstAudioChunkMs": status.get("first_audio_chunk_ms"),
            "outputBytes": status.get("output_bytes"),
            "resolvedAudioFormat": status.get("resolved_audio_format"),
            "resolvedVideoFormat": status.get("resolved_video_format"),
            "resolvedMuxFormat": status.get("resolved_mux_format"),
        },
    }
    print(json.dumps(result, indent=2))


def build_video_args(args: argparse.Namespace) -> argparse.Namespace:
    parser = create_arg_parser()
    video_args = parser.parse_args([])
    video_args.url = args.url
    video_args.host = "127.0.0.1"
    video_args.port = args.port
    video_args.models_dir = args.models_dir
    video_args.model = args.model
    video_args.yt_dlp = args.yt_dlp
    video_args.ffmpeg = args.ffmpeg
    video_args.media_input_mode = args.media_input_mode
    video_args.ytdlp_downloader_ffmpeg = args.ytdlp_downloader_ffmpeg
    video_args.launch_vlc = False
    video_args.stop_on_client_disconnect = False
    video_args.drain_timeout_seconds = 5.0
    return video_args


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
            raise RuntimeError("ffprobe did not return video packets with PTS.")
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


def float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark warmed-model first PTS latency.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--port", type=int, default=47870)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--ffprobe", default=None)
    parser.add_argument("--media-input-mode", choices=("ytdlp-pipe", "direct"), default="ytdlp-pipe")
    parser.add_argument("--ytdlp-downloader-ffmpeg", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=240.0)
    parser.add_argument("--capture-bytes", type=int, default=188 * 512)
    return parser.parse_args()


if __name__ == "__main__":
    main()
