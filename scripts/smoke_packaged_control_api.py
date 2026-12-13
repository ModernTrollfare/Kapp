"""Offline smoke test for the packaged control and media authentication contract."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke_app.components import YtDlpComponentManager
from karaoke_app.control_server import ControlHttpServer, SessionManager
from karaoke_app.stream_output import TransportStreamState, serve_ts_in_thread


TOKEN = "packaging-smoke-token"


def request(url: str, token: str | None = None) -> tuple[int, bytes]:
    headers = {"X-Kapp-Token": token} if token else {}
    try:
        with urlopen(Request(url, headers=headers), timeout=3) as response:
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, exc.read()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--yt-dlp", default=None)
    args = parser.parse_args()
    frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
    control_html = (frontend_dir / "control.html").read_text(encoding="utf-8")
    assert "media-src blob: http://127.0.0.1:*" in control_html
    assert "placeholder-note.svg" in (frontend_dir / "control.css").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="kapp-api-smoke-") as temp_dir:
        user_data = Path(temp_dir)
        components = YtDlpComponentManager(
            Path(args.yt_dlp) if args.yt_dlp else None,
            user_data,
            updates_enabled=False,
        )
        server_args = SimpleNamespace(
            packaged=True,
            ffmpeg="ffmpeg.exe",
            ffprobe="ffprobe.exe",
            models_dir=Path("models"),
            model="UVR_MDXNET_KARA_2.onnx",
        )
        manager = SessionManager()
        server = ControlHttpServer(("127.0.0.1", 0), manager, server_args, components)
        server.access_token = TOKEN
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        base_url = f"http://{host}:{port}"
        assert request(base_url + "/api/app/status")[0] == 401
        status, payload = request(base_url + "/api/app/status", TOKEN)
        assert status == 200 and b'"appName": "Kapp"' in payload
        assert request(base_url + "/", TOKEN)[0] == 404
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

        state = TransportStreamState(queue_max_chunks=2, access_token=TOKEN)
        ts_server, ts_thread = serve_ts_in_thread(state, "127.0.0.1", 0)
        stream_url = str(state.snapshot()["stream_url"])
        assert request(stream_url)[0] == 401
        status_url = stream_url.replace("/stream.ts", "/status")
        assert request(status_url, TOKEN)[0] == 200
        ts_server.shutdown()
        ts_server.server_close()
        ts_thread.join(timeout=3)
    print("Packaged control API smoke passed.")


if __name__ == "__main__":
    main()
