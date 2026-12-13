"""Capture muxed localhost TS output and compare packet timestamps to source."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karaoke_app.ingestion import extend_ffmpeg_http_options
from karaoke_app.source_resolver import resolve_av_media_url


@dataclass(frozen=True)
class PacketProbe:
    stream_type: str
    packet_count: int
    first_pts_seconds: float | None
    last_pts_seconds: float | None
    first_dts_seconds: float | None
    last_dts_seconds: float | None


def main() -> None:
    args = parse_args()
    artifacts_dir = args.artifacts_dir
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    capture_path = artifacts_dir / args.capture_name

    resolved = resolve_av_media_url(args.url, yt_dlp_path=args.yt_dlp)
    ffprobe = args.ffprobe or shutil.which("ffprobe")
    if ffprobe is None:
        raise RuntimeError("ffprobe was not found on PATH. Run through the audio-separator conda env.")

    process = start_stream_cli(args)
    status: dict[str, Any] = {}
    try:
        stream_url = wait_for_line_value(process, "Stream URL:", args.startup_timeout_seconds)
        output_thread = start_output_drain(process)
        status_url = stream_url.replace("/stream.ts", "/status")
        read_seconds, byte_count = capture_stream(
            stream_url,
            capture_path,
            args.read_timeout_seconds,
            args.capture_wall_seconds,
        )
        status = read_status(status_url, args.read_timeout_seconds)
        print(f"CAPTURE_PATH {capture_path.resolve()}")
        print(f"CAPTURE_BYTES {byte_count}")
        print(f"CAPTURE_READ_SECONDS {read_seconds:.2f}")
    finally:
        terminate_process(process)
        if "output_thread" in locals():
            output_thread.join(timeout=5.0)

    output_video = probe_packets(ffprobe, capture_path, "v:0")
    output_cleaned_audio = probe_packets(ffprobe, capture_path, "a:0")
    output_original_audio = probe_packets(ffprobe, capture_path, "a:1")
    source_duration = resolved.duration
    source_video_duration = probe_stream_duration(ffprobe, resolved.video.stream_url, resolved.video.http_headers)
    source_last = source_video_duration or source_duration
    output_duration = packet_probe_duration(output_video) or packet_probe_duration(output_cleaned_audio)
    shortfall = None
    if source_last is not None and output_duration is not None:
        shortfall = source_last - output_duration

    result = {
        "url": args.url,
        "source": {
            "title": resolved.title,
            "extractor": resolved.extractor,
            "durationSeconds": source_duration,
            "videoFormat": resolved.video.format_id,
            "audioFormat": resolved.audio.format_id,
            "videoDurationSeconds": source_video_duration,
            "comparisonLastTimestampSeconds": source_last,
        },
        "capture": {
            "path": str(capture_path.resolve()),
            "bytes": byte_count,
            "readSeconds": read_seconds,
        },
        "output": {
            "video": packet_probe_to_dict(output_video),
            "cleanedAudio": packet_probe_to_dict(output_cleaned_audio),
            "originalAudio": packet_probe_to_dict(output_original_audio),
            "comparisonTimelineSeconds": output_duration,
        },
        "comparison": {
            "sourceLastTimestampSeconds": source_last,
            "outputTimelineSeconds": output_duration,
            "shortfallSeconds": shortfall,
            "passesTolerance": shortfall is not None and shortfall <= args.tolerance_seconds,
            "toleranceSeconds": args.tolerance_seconds,
        },
        "status": status,
    }

    print(json.dumps(result, indent=2))
    if args.metrics_json is not None:
        args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
        args.metrics_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"METRICS_JSON {args.metrics_json.resolve()}")

    if shortfall is None:
        raise RuntimeError("Could not compare source and output timestamps.")
    if shortfall > args.tolerance_seconds:
        raise RuntimeError(
            f"Output stream timeline ends {shortfall:.2f}s before source "
            f"({output_duration:.2f}s vs {source_last:.2f}s)."
        )


def start_stream_cli(args: argparse.Namespace) -> subprocess.Popen[str]:
    command = [
        sys.executable,
        "-m",
        "karaoke_app.video_stream_cli",
        "--url",
        args.url,
        "--port",
        str(args.port),
        "--status-interval-seconds",
        str(args.status_interval_seconds),
        "--drain-timeout-seconds",
        str(args.drain_timeout_seconds),
        "--media-input-mode",
        args.media_input_mode,
    ]
    if args.max_windows is not None:
        command.extend(["--max-windows", str(args.max_windows)])
    if args.yt_dlp is not None:
        command.extend(["--yt-dlp", args.yt_dlp])
    if args.ffmpeg is not None:
        command.extend(["--ffmpeg", args.ffmpeg])
    if not args.realtime_video:
        command.append("--no-realtime-video")
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def capture_stream(
    stream_url: str,
    capture_path: Path,
    timeout_seconds: float,
    capture_wall_seconds: float | None,
) -> tuple[float, int]:
    started_at = time.perf_counter()
    byte_count = 0
    with urllib.request.urlopen(stream_url, timeout=timeout_seconds) as response:
        with capture_path.open("wb") as output:
            while True:
                if capture_wall_seconds is not None and time.perf_counter() - started_at >= capture_wall_seconds:
                    break
                chunk = response.read(188 * 256)
                if not chunk:
                    break
                output.write(chunk)
                byte_count += len(chunk)
    return time.perf_counter() - started_at, byte_count


def read_status(status_url: str, timeout_seconds: float) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(status_url, timeout=timeout_seconds) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - diagnostics should not mask capture.
        return {"statusReadError": str(exc)}


def probe_packets(ffprobe: str, source: Path | str, selector: str) -> PacketProbe:
    data = run_ffprobe_json(
        ffprobe,
        [
            "-select_streams",
            selector,
            "-show_entries",
            "packet=pts_time,dts_time",
            "-of",
            "json",
            str(source),
        ],
    )
    packets = data.get("packets")
    if not isinstance(packets, list):
        packets = []
    pts_values = [float(value) for value in packet_values(packets, "pts_time")]
    dts_values = [float(value) for value in packet_values(packets, "dts_time")]
    return PacketProbe(
        stream_type=selector,
        packet_count=len(packets),
        first_pts_seconds=pts_values[0] if pts_values else None,
        last_pts_seconds=pts_values[-1] if pts_values else None,
        first_dts_seconds=dts_values[0] if dts_values else None,
        last_dts_seconds=dts_values[-1] if dts_values else None,
    )


def probe_stream_duration(ffprobe: str, stream_url: str, headers: Mapping[str, str]) -> float | None:
    try:
        options: list[str] = []
        extend_ffmpeg_http_options(options, headers)
        data = run_ffprobe_json(
            ffprobe,
            [
                *options,
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                stream_url,
            ],
        )
    except RuntimeError as exc:
        print(f"SOURCE_FFPROBE_DURATION_ERROR {exc}")
        return None
    duration = data.get("format", {}).get("duration")
    try:
        return float(duration)
    except (TypeError, ValueError):
        return None


def run_ffprobe_json(ffprobe: str, args: list[str]) -> dict[str, Any]:
    command = [ffprobe, "-v", "error", *args]
    process = subprocess.run(command, check=False, capture_output=True, text=True, encoding="utf-8")
    if process.returncode != 0:
        raise RuntimeError(process.stderr.strip() or f"ffprobe failed with exit code {process.returncode}")
    return json.loads(process.stdout)


def packet_values(packets: list[Any], field: str) -> list[str]:
    values = []
    for packet in packets:
        if not isinstance(packet, dict):
            continue
        value = packet.get(field)
        if value is not None:
            values.append(str(value))
    return values


def packet_probe_to_dict(probe: PacketProbe) -> dict[str, Any]:
    return {
        "streamType": probe.stream_type,
        "packetCount": probe.packet_count,
        "firstPtsSeconds": probe.first_pts_seconds,
        "lastPtsSeconds": probe.last_pts_seconds,
        "firstDtsSeconds": probe.first_dts_seconds,
        "lastDtsSeconds": probe.last_dts_seconds,
    }


def packet_probe_duration(probe: PacketProbe) -> float | None:
    if probe.first_pts_seconds is None or probe.last_pts_seconds is None:
        return None
    return probe.last_pts_seconds - probe.first_pts_seconds


def wait_for_line_value(process: subprocess.Popen[str], prefix: str, timeout_seconds: float) -> str:
    assert process.stdout is not None
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        line = process.stdout.readline()
        if line:
            print(line, end="")
            if line.startswith(prefix):
                return line.split(": ", 1)[1].strip()
        elif process.poll() is not None:
            break
    dump_remaining_output(process)
    raise RuntimeError(f"video_stream_cli did not print {prefix}")


def dump_remaining_output(process: subprocess.Popen[str]) -> None:
    if process.stdout is None:
        return
    deadline = time.time() + 5
    while time.time() < deadline:
        line = process.stdout.readline()
        if not line:
            if process.poll() is not None:
                break
            continue
        print(line, end="")


def start_output_drain(process: subprocess.Popen[str]) -> threading.Thread:
    def drain() -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            print(line, end="")

    thread = threading.Thread(target=drain, name="video-stream-cli-output-drain", daemon=True)
    thread.start()
    return thread


def terminate_process(process: subprocess.Popen[str]) -> None:
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.terminate()
        process.wait(timeout=10)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=AEVaK0e1kTE")
    parser.add_argument("--port", type=int, default=47813)
    parser.add_argument("--max-windows", type=int, default=None)
    parser.add_argument("--artifacts-dir", type=Path, default=Path("artifacts"))
    parser.add_argument("--capture-name", default="video-stream-capture.ts")
    parser.add_argument("--metrics-json", type=Path, default=Path("artifacts/video-stream-timestamps.json"))
    parser.add_argument("--tolerance-seconds", type=float, default=3.0)
    parser.add_argument("--startup-timeout-seconds", type=float, default=180.0)
    parser.add_argument("--read-timeout-seconds", type=float, default=420.0)
    parser.add_argument("--capture-wall-seconds", type=float, default=None)
    parser.add_argument("--status-interval-seconds", type=float, default=5.0)
    parser.add_argument("--drain-timeout-seconds", type=float, default=60.0)
    parser.add_argument("--media-input-mode", choices=("direct", "ytdlp-pipe"), default="direct")
    parser.add_argument("--realtime-video", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--ffprobe", default=None)
    parser.add_argument("--yt-dlp", default=None)
    return parser.parse_args()


if __name__ == "__main__":
    main()
