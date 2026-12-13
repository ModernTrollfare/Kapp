"""Run two queued tracks through natural EOF via the control-server API."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any


def main() -> None:
    args = parse_args()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "karaoke_app.control_server",
            "--port",
            str(args.port),
            "--inference-provider",
            args.inference_provider,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    results: list[dict[str, Any]] = []
    try:
        base_url = wait_for_control_url(process, args.startup_timeout_seconds)
        output_thread = threading.Thread(target=drain_process_output, args=(process,), daemon=True)
        output_thread.start()
        wait_for_ready(base_url, args.startup_timeout_seconds)
        payload = {"url": args.url, "launchVlc": False, "streamPort": 0}
        first = post_json(f"{base_url}api/queue/add", payload, args.request_timeout_seconds)
        first_id = int((first.get("current") or {}).get("id") or 0)
        item_ids = [first_id]
        last_status = first
        for _ in range(args.items - 1):
            last_status = post_json(f"{base_url}api/queue/add", payload, args.request_timeout_seconds)
            queued = last_status.get("queue") or []
            item_ids.append(int((queued[-1] if queued else {}).get("id") or 0))
        if any(item_id <= 0 for item_id in item_ids):
            raise RuntimeError(f"Expected active and queued items, got {last_status}")

        for expected_id in item_ids:
            status = wait_for_current(base_url, expected_id, args.startup_timeout_seconds)
            session = status.get("session") or {}
            stream_url = str(session.get("stream_url") or "")
            if not stream_url:
                raise RuntimeError(f"Session {expected_id} did not expose a stream URL: {status}")
            started_at = time.perf_counter()
            monitor = StatusMonitor(base_url)
            monitor.start()
            try:
                ts_bytes = read_complete_stream(stream_url, args.playback_timeout_seconds)
            except Exception as exc:
                raise RuntimeError(
                    f"Stream {expected_id} failed while draining: {exc}; last status={monitor.last_status}"
                ) from exc
            finally:
                monitor.stop()
            wall_seconds = time.perf_counter() - started_at
            tracks = probe_tracks(args.ffprobe, ts_bytes)
            validate_tracks(tracks, args.source_duration_seconds, args.timeline_tolerance_seconds)
            post_json(f"{base_url}api/session/complete", {}, args.request_timeout_seconds)
            results.append(
                {
                    "itemId": expected_id,
                    "bytes": len(ts_bytes),
                    "wallSeconds": wall_seconds,
                    "tracks": tracks,
                }
            )

        final_status = wait_for_idle(base_url, args.startup_timeout_seconds)
        final_session = final_status.get("session") or {}
        if final_session.get("error"):
            raise RuntimeError(f"Final session reported an error: {final_session.get('error')}")
        if int(final_session.get("underrun_count") or 0) != 0:
            raise RuntimeError(f"Final session reported underruns: {final_session}")
        if final_session.get("muxer_state") != "exited:0":
            raise RuntimeError(f"Final muxer did not exit cleanly: {final_session}")
        print(json.dumps({"passed": True, "items": results, "finalSession": final_session}, indent=2))
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        if "output_thread" in locals():
            output_thread.join(timeout=5)


def drain_process_output(process: subprocess.Popen[str]) -> None:
    assert process.stdout is not None
    for _line in process.stdout:
        pass


def read_complete_stream(url: str, timeout_seconds: float) -> bytes:
    started_at = time.perf_counter()
    data = bytearray()
    with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
        while True:
            if time.perf_counter() - started_at > timeout_seconds:
                raise RuntimeError(f"Timed out draining {url} after {timeout_seconds:.1f}s")
            chunk = response.read(188 * 512)
            if not chunk:
                break
            data.extend(chunk)
    if len(data) < 188 or data[0] != 0x47:
        raise RuntimeError(f"Stream did not contain MPEG-TS framing ({len(data)} bytes).")
    return bytes(data)


class StatusMonitor:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.last_status: dict[str, Any] = {}
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="full-smoke-status-monitor", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=5)

    def _run(self) -> None:
        while not self.stop_event.wait(1.0):
            try:
                self.last_status = get_json(f"{self.base_url}api/session/status", 5)
            except Exception as exc:  # noqa: BLE001 - preserve the last useful status.
                self.last_status = {"monitorError": str(exc), "previous": self.last_status}


def probe_tracks(ffprobe: str, ts_bytes: bytes) -> dict[str, dict[str, float | int]]:
    tracks: dict[str, dict[str, float | int]] = {}
    for selector in ("v:0", "a:0", "a:1"):
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                selector,
                "-show_entries",
                "packet=pts_time",
                "-of",
                "json",
                "pipe:0",
            ],
            input=ts_bytes,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode("utf-8", errors="replace").strip())
        packets = json.loads(completed.stdout).get("packets") or []
        values = [float(packet["pts_time"]) for packet in packets if packet.get("pts_time") is not None]
        if not values:
            raise RuntimeError(f"No PTS packets found for {selector}.")
        tracks[selector] = {
            "packets": len(values),
            "firstPts": values[0],
            "lastPts": values[-1],
            "timeline": values[-1] - values[0],
        }
    return tracks


def validate_tracks(
    tracks: dict[str, dict[str, float | int]],
    source_duration: float,
    tolerance: float,
) -> None:
    first_pts = [float(track["firstPts"]) for track in tracks.values()]
    if max(first_pts) - min(first_pts) > 0.1:
        raise RuntimeError(f"Track starts differ by more than 100ms: {tracks}")
    video_timeline = float(tracks["v:0"]["timeline"])
    if abs(source_duration - video_timeline) > tolerance:
        raise RuntimeError(f"Video timeline differs from source by more than {tolerance}s: {tracks}")
    for selector in ("a:0", "a:1"):
        if float(tracks[selector]["timeline"]) < video_timeline - tolerance:
            raise RuntimeError(f"Audio track {selector} does not cover the video timeline: {tracks}")


def wait_for_control_url(process: subprocess.Popen[str], timeout_seconds: float) -> str:
    assert process.stdout is not None
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        line = process.stdout.readline()
        if line.startswith("Control UI:"):
            return line.split(": ", 1)[1].strip()
        if process.poll() is not None:
            raise RuntimeError(f"Control server exited during startup ({process.returncode}).")
    raise RuntimeError("Timed out waiting for the control server URL.")


def wait_for_ready(base_url: str, timeout_seconds: float) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        status = get_json(f"{base_url}api/session/status", 10)
        if (status.get("app") or {}).get("ready"):
            return
        time.sleep(0.5)
    raise RuntimeError("Backend model did not become ready.")


def wait_for_current(base_url: str, item_id: int, timeout_seconds: float) -> dict[str, Any]:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        status = get_json(f"{base_url}api/session/status", 10)
        current = status.get("current") or {}
        session = status.get("session") or {}
        if session.get("error"):
            raise RuntimeError(f"Session {item_id} failed: {session.get('error')}")
        if int(current.get("id") or 0) == item_id:
            return status
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for queue item {item_id}.")


def wait_for_idle(base_url: str, timeout_seconds: float) -> dict[str, Any]:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        status = get_json(f"{base_url}api/session/status", 10)
        if not status.get("active") and not status.get("queue"):
            return status
        time.sleep(0.25)
    raise RuntimeError("Control server did not return to idle after queue completion.")


def get_json(url: str, timeout_seconds: float) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def post_json(url: str, payload: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return get_json_request(request, timeout_seconds)


def get_json_request(request: urllib.request.Request, timeout_seconds: float) -> dict[str, Any]:
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=a772kuDLGO8")
    parser.add_argument("--port", type=int, default=47904)
    parser.add_argument("--items", type=int, default=2)
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--inference-provider", choices=("auto", "dml", "coreml", "cpu"), default="auto")
    parser.add_argument("--startup-timeout-seconds", type=float, default=180.0)
    parser.add_argument("--playback-timeout-seconds", type=float, default=180.0)
    parser.add_argument("--request-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--source-duration-seconds", type=float, default=92.092)
    parser.add_argument("--timeline-tolerance-seconds", type=float, default=1.0)
    return parser.parse_args()


if __name__ == "__main__":
    main()
