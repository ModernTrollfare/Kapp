"""Smoke-test the localhost stream CLI by reading WAV bytes over HTTP."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
import urllib.request


def main() -> None:
    args = parse_args()
    command = [
        sys.executable,
        "-m",
        "karaoke_app.stream_cli",
        "--port",
        str(args.port),
        "--max-windows",
        str(args.max_windows),
        "--status-interval-seconds",
        "1",
    ]
    if args.url:
        command.extend(["--url", args.url])
    else:
        command.extend(["--input", args.input])
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        stream_url = wait_for_stream_url(process, args.timeout_seconds)
        with urllib.request.urlopen(stream_url, timeout=args.timeout_seconds) as response:
            data = response.read(args.read_bytes)

        print(f"CLIENT_READ_BYTES {len(data)}")
        print(f"CLIENT_HEADER {data[:12]!r}")
        if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            raise RuntimeError("Stream did not start with a WAV header.")
        if len(data) <= 44:
            dump_remaining_output(process)
            raise RuntimeError("Stream did not include PCM payload.")
    finally:
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)


def dump_remaining_output(process: subprocess.Popen[str]) -> None:
    if process.stdout is None:
        return
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            line = process.stdout.readline()
            if not line:
                if process.poll() is not None:
                    break
                continue
            print(line, end="")
    except Exception as exc:  # noqa: BLE001 - diagnostics only.
        print(f"Failed to read remaining process output: {exc}")


def wait_for_stream_url(process: subprocess.Popen[str], timeout_seconds: float) -> str:
    assert process.stdout is not None
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        line = process.stdout.readline()
        if line:
            print(line, end="")
            if line.startswith("Stream URL:"):
                return line.split(": ", 1)[1].strip()
        elif process.poll() is not None:
            break
    raise RuntimeError("stream_cli did not print a stream URL.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=47801)
    parser.add_argument("--input", default="testAsset/generated_test.wav")
    parser.add_argument("--url", default=None)
    parser.add_argument("--max-windows", type=int, default=3)
    parser.add_argument("--read-bytes", type=int, default=200_000)
    parser.add_argument("--timeout-seconds", type=float, default=90.0)
    return parser.parse_args()


if __name__ == "__main__":
    main()
