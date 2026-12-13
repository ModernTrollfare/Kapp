"""Smoke-test the local web control server and session API."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request


def main() -> None:
    args = parse_args()
    command = [
        sys.executable,
        "-m",
        "karaoke_app.control_server",
        "--port",
        str(args.port),
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        control_url = wait_for_line_value(process, "Control UI:", args.timeout_seconds)
        html = get_bytes(control_url, args.timeout_seconds)
        if b"Karaoke Control" not in html:
            raise RuntimeError("Control UI HTML did not contain the expected title.")
        if b"mpegts.js" not in html or b"browserPlayer" not in html:
            raise RuntimeError("Control UI HTML did not include the browser MPEG-TS player.")
        if b"debugBackdrop" not in html or b"nowTitle" not in html or b"artwork" not in html:
            raise RuntimeError("Control UI HTML did not include the redesigned sidebar/debug shell.")
        if b'class=\"grid\" id=\"metrics\"' in html or b'id=\"currentItem\"' in html:
            raise RuntimeError("Control UI HTML still contains old always-visible diagnostics/current item blocks.")
        control_css = get_bytes(f"{control_url}static/control.css", args.timeout_seconds)
        if b"modal-backdrop" not in control_css:
            raise RuntimeError("Control UI CSS did not include debug modal styling.")
        control_js = get_bytes(f"{control_url}static/control.js", args.timeout_seconds)
        if b"audioTracks" not in control_js or b"selectBrowserAudioTrack" not in control_js:
            raise RuntimeError("Control UI JS did not include browser audio-track switching.")
        vendor_js = get_bytes(f"{control_url}vendor/mpegts/1.8.0/mpegts.js", args.timeout_seconds)
        if b"MPEGTS" not in vendor_js and b"mpegts" not in vendor_js:
            raise RuntimeError("Vendored mpegts.js did not look like the expected player bundle.")

        idle = get_json(f"{control_url}api/session/status", args.timeout_seconds)
        if idle.get("active"):
            raise RuntimeError("Expected initial control server state to be idle.")
        app_status = wait_for_app_ready(control_url, args.timeout_seconds)
        print(f"CONTROL_APP_READY {app_status.get('ready')}")

        start_payload = {
            "url": args.url,
            "launchVlc": False,
            "audioMode": "original",
            "vlcFullscreen": True,
            "maxWindows": args.max_windows,
            "streamPort": 0,
        }
        started = post_json(f"{control_url}api/queue/add", start_payload, args.timeout_seconds)
        if not started.get("active"):
            raise RuntimeError("Expected first queued item to auto-start playback.")
        first_current = started.get("current") or {}
        if not first_current:
            raise RuntimeError(f"Expected auto-started queued item to become current. Status: {started}")

        queued = post_json(f"{control_url}api/queue/add", start_payload, args.timeout_seconds)
        queue = queued.get("queue") or []
        if not isinstance(queue, list) or len(queue) != 1:
            raise RuntimeError(f"Expected one queued item after queue add. Status: {queued}")
        queued_id = queue[0].get("id")
        if not queue[0].get("title") or queue[0].get("title") == queue[0].get("url"):
            raise RuntimeError(f"Expected queued item preview metadata. Queue item: {queue[0]}")

        status = wait_for_source_metadata(control_url, args.timeout_seconds)
        session = status.get("session") or {}
        print(f"CONTROL_STREAM_URL {session.get('stream_url')}")
        print(f"CONTROL_AUDIO_MODE {session.get('preferred_audio_mode')}")
        if session.get("preferred_audio_mode") != "original":
            raise RuntimeError(f"Expected original audio mode. Session: {session}")
        if not session.get("source_title"):
            raise RuntimeError(f"Expected active source title metadata. Session: {session}")
        if not session.get("source_thumbnail_url"):
            raise RuntimeError(f"Expected active source thumbnail metadata. Session: {session}")
        if int(session.get("audio_track_count") or 0) < 2 or not session.get("original_audio_track_enabled"):
            raise RuntimeError(f"Expected cleaned and original audio tracks. Session: {session}")

        reloaded = post_json(f"{control_url}api/session/reload", {}, args.timeout_seconds)
        reloaded_current = reloaded.get("current") or {}
        reloaded_queue = reloaded.get("queue") or []
        if not reloaded.get("active") or reloaded_current.get("id") != first_current.get("id"):
            raise RuntimeError(f"Expected reload to restart the current queue item. Status: {reloaded}")
        if len(reloaded_queue) != 1 or reloaded_queue[0].get("id") != queued_id:
            raise RuntimeError(f"Expected reload to preserve the pending queue. Status: {reloaded}")
        reloaded_status = wait_for_source_metadata(control_url, args.timeout_seconds)
        print(f"CONTROL_RELOADED {reloaded_current.get('id')}")
        print(f"CONTROL_RELOAD_STREAM {(reloaded_status.get('session') or {}).get('stream_url')}")

        skipped = post_json(f"{control_url}api/queue/skip", {}, args.timeout_seconds)
        current = skipped.get("current") or {}
        if not skipped.get("active") or current.get("id") != queued_id:
            raise RuntimeError(f"Expected skip to advance to queued item {queued_id}. Status: {skipped}")
        skipped_status = wait_for_processed_windows(control_url, args.timeout_seconds)
        skipped_session = skipped_status.get("session") or {}
        print(f"CONTROL_SKIPPED_TO {current.get('id')}")
        print(f"CONTROL_SKIP_WINDOWS {skipped_session.get('processed_windows')}")
        print(f"CONTROL_UNDERRUNS {skipped_session.get('underrun_count')}")
        if int(skipped_session.get("underrun_count") or 0) != 0:
            raise RuntimeError(f"Expected zero underruns. Session: {skipped_session}")
        assert_transport_stream(skipped_session.get("stream_url"), args.timeout_seconds)

        stopped = post_json(f"{control_url}api/session/stop", {}, args.timeout_seconds)
        if stopped.get("active"):
            raise RuntimeError("Expected stopped session to be inactive.")
        print("CONTROL_STOPPED true")
    finally:
        terminate_process(process)


def wait_for_processed_windows(control_url: str, timeout_seconds: float) -> dict[str, object]:
    deadline = time.time() + timeout_seconds
    last_status: dict[str, object] = {}
    while time.time() < deadline:
        last_status = get_json(f"{control_url}api/session/status", timeout_seconds)
        session = last_status.get("session") or {}
        if isinstance(session, dict) and int(session.get("processed_windows") or 0) > 0:
            return last_status
        time.sleep(1.0)
    raise RuntimeError(f"Timed out waiting for processed windows. Last status: {last_status}")


def wait_for_source_metadata(control_url: str, timeout_seconds: float) -> dict[str, object]:
    deadline = time.time() + timeout_seconds
    last_status: dict[str, object] = {}
    while time.time() < deadline:
        last_status = get_json(f"{control_url}api/session/status", timeout_seconds)
        session = last_status.get("session") or {}
        if (
            last_status.get("active")
            and isinstance(session, dict)
            and session.get("source_title")
            and session.get("source_thumbnail_url")
        ):
            return last_status
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for source metadata. Last status: {last_status}")


def wait_for_app_ready(control_url: str, timeout_seconds: float) -> dict[str, object]:
    deadline = time.time() + timeout_seconds
    last_status: dict[str, object] = {}
    while time.time() < deadline:
        last_status = get_json(f"{control_url}api/app/status", timeout_seconds)
        if last_status.get("ready"):
            return last_status
        if last_status.get("state") == "error":
            raise RuntimeError(f"Backend warmup failed. Status: {last_status}")
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for backend warmup. Last status: {last_status}")


def get_bytes(url: str, timeout_seconds: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
        return response.read()


def get_json(url: str, timeout_seconds: float) -> dict[str, object]:
    return json.loads(get_bytes(url, timeout_seconds).decode("utf-8"))


def get_prefix(url: str, byte_count: int, timeout_seconds: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
        return response.read(byte_count)


def assert_transport_stream(url: object, timeout_seconds: float) -> None:
    if not isinstance(url, str) or not url:
        raise RuntimeError(f"Expected stream URL, got {url!r}")
    payload = get_prefix(url, 188 * 5, timeout_seconds)
    if len(payload) < 188:
        raise RuntimeError(f"Expected MPEG-TS payload from {url}, got {len(payload)} bytes")
    sync_offsets = range(0, len(payload) - 187, 188)
    if not any(payload[offset] == 0x47 for offset in sync_offsets):
        raise RuntimeError(f"Expected MPEG-TS sync-byte framing from {url}. First bytes: {payload[:16]!r}")
    print(f"CONTROL_TS_BYTES {len(payload)}")


def post_json(url: str, payload: dict[str, object], timeout_seconds: float) -> dict[str, object]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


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
    raise RuntimeError(f"control_server did not print {prefix}")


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


def terminate_process(process: subprocess.Popen[str]) -> None:
    try:
        process.terminate()
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=AEVaK0e1kTE")
    parser.add_argument("--port", type=int, default=47901)
    parser.add_argument("--max-windows", type=int, default=3)
    parser.add_argument("--timeout-seconds", type=float, default=180.0)
    return parser.parse_args()


if __name__ == "__main__":
    main()
