"""Smoke-test muxed video stream by reading MPEG-TS bytes over HTTP."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import urllib.request


def main() -> None:
    args = parse_args()
    command = [
        sys.executable,
        "-m",
        "karaoke_app.video_stream_cli",
        "--url",
        args.url,
        "--port",
        str(args.port),
        "--max-windows",
        str(args.max_windows),
        "--audio-mode",
        args.audio_mode,
        "--inference-provider",
        args.inference_provider,
        "--adaptive-max-context-seconds",
        str(args.adaptive_max_context_seconds),
        "--media-start-timeout-seconds",
        str(args.media_start_timeout_seconds),
        "--status-interval-seconds",
        "1",
    ]
    if args.yt_dlp is not None:
        command.extend(("--yt-dlp", args.yt_dlp))
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    output_thread: threading.Thread | None = None
    try:
        stream_url = wait_for_line_value(process, "Stream URL:", args.timeout_seconds)
        output_thread = threading.Thread(target=drain_process_output, args=(process,), daemon=True)
        setattr(process, "_kapp_output_drainer", output_thread)
        output_thread.start()
        status_url = stream_url.replace("/stream.ts", "/status")
        with urllib.request.urlopen(stream_url, timeout=args.timeout_seconds) as response:
            started_at = time.perf_counter()
            data = response.read() if args.read_to_eof else response.read(args.read_bytes)
            read_elapsed = time.perf_counter() - started_at
        print(f"CLIENT_READ_BYTES {len(data)}")
        print(f"CLIENT_READ_SECONDS {read_elapsed:.2f}")
        print(f"CLIENT_HEADER {data[:16]!r}")
        capture_path = args.capture_path
        if capture_path is None and args.expect_audio_tracks is not None:
            capture_path = Path("artifacts") / "smoke_video_stream.ts"
        if capture_path is not None:
            capture_path.parent.mkdir(parents=True, exist_ok=True)
            capture_path.write_bytes(data)
            print(f"CLIENT_CAPTURE {capture_path}")
        with urllib.request.urlopen(status_url, timeout=args.timeout_seconds) as response:
            status = json.loads(response.read().decode("utf-8"))
        if not is_ts_payload(data):
            print(f"STATUS_ERROR {status.get('error')}")
            print(f"STATUS_STATE {status.get('state')}")
            print(f"STATUS_MUXER {status.get('muxer_state')}")
            dump_remaining_output(process)
            assert_ts_payload(data)
        print(f"STATUS_WINDOWS {status.get('processed_windows')}")
        print(f"STATUS_PROVIDERS {status.get('providers')}")
        print(f"STATUS_UNDERRUNS {status.get('underrun_count')}")
        if args.inference_provider == "dml" and "DmlExecutionProvider" not in (status.get("providers") or []):
            dump_remaining_output(process)
            raise RuntimeError(f"DirectML was requested but not active. Status: {status}")
        if int(status.get("processed_windows") or 0) <= 0:
            dump_remaining_output(process)
            raise RuntimeError("Status did not report processed windows.")
        if int(status.get("underrun_count") or 0) != 0:
            dump_remaining_output(process)
            raise RuntimeError("Status reported underruns.")
        if int(status.get("audio_track_count") or 0) != 2:
            dump_remaining_output(process)
            raise RuntimeError(f"Expected status to report two audio tracks. Status: {status}")
        if not status.get("original_audio_track_enabled"):
            dump_remaining_output(process)
            raise RuntimeError(f"Expected original audio track to be enabled. Status: {status}")
        if status.get("preferred_audio_mode") != args.audio_mode:
            dump_remaining_output(process)
            raise RuntimeError(f"Expected preferred audio mode {args.audio_mode}. Status: {status}")
        if args.expect_audio_tracks is not None:
            assert_audio_track_count(capture_path, args.expect_audio_tracks, args.ffprobe, args.timeout_seconds)
        if args.minimum_read_seconds is not None and read_elapsed < args.minimum_read_seconds:
            dump_remaining_output(process)
            raise RuntimeError(
                f"Stream ended too quickly: {read_elapsed:.2f}s < {args.minimum_read_seconds:.2f}s."
            )
    finally:
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
        if output_thread is not None:
            output_thread.join(timeout=5)


def assert_ts_payload(data: bytes) -> None:
    if not is_ts_payload(data):
        if len(data) < 188 * 2:
            raise RuntimeError("Stream did not include enough MPEG-TS payload.")
        raise RuntimeError("MPEG-TS sync bytes were not found.")


def is_ts_payload(data: bytes) -> bool:
    if len(data) < 188 * 2:
        return False
    for offset in range(0, min(len(data) - 188, 188 * 5), 188):
        if data[offset] != 0x47:
            return False
    return True


def assert_audio_track_count(
    capture_path: Path | None,
    expected_count: int,
    ffprobe_path: str | None,
    timeout_seconds: float,
) -> None:
    if capture_path is None:
        raise RuntimeError("No capture path was available for audio-track probing.")
    ffprobe = ffprobe_path or shutil.which("ffprobe")
    if ffprobe is None:
        raise RuntimeError("ffprobe was not found on PATH.")
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "stream=index,codec_type:stream_tags=title",
        "-of",
        "json",
        str(capture_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout_seconds, check=True)
    payload = json.loads(result.stdout)
    streams = payload.get("streams") or []
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    titles = [((stream.get("tags") or {}).get("title") or "") for stream in audio_streams]
    print(f"PROBE_AUDIO_TRACKS {len(audio_streams)}")
    print(f"PROBE_AUDIO_TITLES {titles}")
    if len(audio_streams) != expected_count:
        raise RuntimeError(f"Expected {expected_count} audio tracks, found {len(audio_streams)}.")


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
    drainer = getattr(process, "_kapp_output_drainer", None)
    if isinstance(drainer, threading.Thread) and drainer.is_alive():
        return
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


def drain_process_output(process: subprocess.Popen[str]) -> None:
    if process.stdout is None:
        return
    for line in process.stdout:
        print(line, end="")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=AEVaK0e1kTE")
    parser.add_argument("--port", type=int, default=47811)
    parser.add_argument("--max-windows", type=int, default=3)
    parser.add_argument("--audio-mode", choices=("cleaned", "original"), default="cleaned")
    parser.add_argument("--inference-provider", choices=("auto", "dml", "coreml", "cpu"), default="auto")
    parser.add_argument("--adaptive-max-context-seconds", type=float, default=20.0)
    parser.add_argument("--media-start-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--read-bytes", type=int, default=300_000)
    parser.add_argument("--read-to-eof", action="store_true")
    parser.add_argument("--capture-path", type=Path, default=None)
    parser.add_argument("--expect-audio-tracks", type=int, default=None)
    parser.add_argument("--minimum-read-seconds", type=float, default=None)
    parser.add_argument("--timeout-seconds", type=float, default=150.0)
    parser.add_argument("--ffprobe", default=None)
    return parser.parse_args()


if __name__ == "__main__":
    main()
