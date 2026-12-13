"""Start the backend from a managed runtime and require model readiness."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import Request, urlopen


TOKEN = "kapp-managed-runtime-smoke"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models-dir", type=Path, required=True)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--ffprobe", type=Path, required=True)
    parser.add_argument("--yt-dlp", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()
    command = [
        sys.executable, "-m", "karaoke_app.control_server",
        "--host", "127.0.0.1", "--port", "0",
        "--models-dir", str(args.models_dir.resolve()),
        "--model", "UVR_MDXNET_KARA_2.onnx",
        "--inference-provider", "dml",
        "--ffmpeg", str(args.ffmpeg.resolve()),
        "--ffprobe", str(args.ffprobe.resolve()),
        "--yt-dlp", str(args.yt_dlp.resolve()),
        "--packaged", "--disable-ytdlp-updates",
    ]
    environment = os.environ.copy()
    environment["KARAOKE_CONTROL_TOKEN"] = TOKEN
    environment["PYTHONPATH"] = str(Path.cwd())
    runtime_paths = [Path(sys.prefix), Path(sys.prefix) / "Library" / "bin", Path(sys.prefix) / "Scripts", args.ffmpeg.resolve().parent]
    environment["PATH"] = os.pathsep.join(str(item) for item in runtime_paths) + os.pathsep + environment.get("PATH", "")
    with tempfile.TemporaryDirectory(prefix="kapp-managed-backend-") as user_data:
        command.extend(["--user-data-dir", user_data])
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
        )
        try:
            event = read_listening_event(process, 30.0)
            base_url = f"http://127.0.0.1:{event['port']}"
            status = wait_ready(base_url, args.timeout)
            providers = status.get("providers") or status.get("model", {}).get("providers") or []
            if "DmlExecutionProvider" not in providers:
                raise RuntimeError(f"Managed backend did not select DirectML: {providers}")
            request_json(base_url + "/api/app/shutdown", method="POST", payload={})
            process.wait(timeout=20)
            if process.returncode != 0:
                raise RuntimeError(f"Backend exited with {process.returncode}.")
            print(json.dumps({
                "state": status.get("state"),
                "providers": providers,
                "warmupLatencyMs": status.get("warmupLatencyMs"),
                "runtime": sys.executable,
            }, indent=2))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()


def read_listening_event(process: subprocess.Popen[str], timeout: float) -> dict[str, object]:
    assert process.stdout is not None
    result: queue.Queue[str] = queue.Queue()
    threading.Thread(target=lambda: result.put(process.stdout.readline()), daemon=True).start()
    try:
        line = result.get(timeout=timeout)
    except queue.Empty as exc:
        raise RuntimeError("Backend did not publish its listening event.") from exc
    if not line:
        raise RuntimeError("Backend exited before publishing its listening event: " + read_stderr(process))
    event = json.loads(line)
    if event.get("event") != "listening":
        raise RuntimeError(f"Unexpected backend startup event: {event}")
    return event


def wait_ready(base_url: str, timeout: float) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    last: dict[str, object] = {}
    while time.monotonic() < deadline:
        last = request_json(base_url + "/api/app/status")
        if last.get("ready"):
            return last
        if last.get("state") == "error":
            raise RuntimeError(str(last.get("error") or "Backend warmup failed."))
        time.sleep(0.5)
    raise RuntimeError(f"Backend did not become ready: {last}")


def request_json(url: str, method: str = "GET", payload: dict[str, object] | None = None) -> dict[str, object]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"X-Kapp-Token": TOKEN}
    if body is not None:
        headers["Content-Type"] = "application/json"
    with urlopen(Request(url, data=body, method=method, headers=headers), timeout=5) as response:
        return json.loads(response.read())


def read_stderr(process: subprocess.Popen[str]) -> str:
    assert process.stderr is not None
    return process.stderr.read().strip()


if __name__ == "__main__":
    main()
