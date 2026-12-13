# Audio-Only Localhost Stream

The v1 CLI can serve processed instrumental audio over localhost as a WAV-style
stream. It is intended for VLC or another local player to consume.

## Run With URL Ingestion

```powershell
conda run -n audio-separator python -m karaoke_app.stream_cli --url "<authorized-media-url>"
```

The CLI prints:

- stream URL, usually `http://127.0.0.1:47800/stream.wav`
- status URL, usually `http://127.0.0.1:47800/status`
- periodic diagnostics for model latency, output duration, queue depth, and underruns

Open the stream URL in VLC.

## Run With Local Fixture

```powershell
conda run -n audio-separator python -m karaoke_app.stream_cli --input testAsset/generated_test.wav
```

## Launch VLC From The CLI

```powershell
conda run -n audio-separator python -m karaoke_app.stream_cli --url "<authorized-media-url>" --launch-vlc
```

The default VLC path is `C:\Program Files\VideoLAN\VLC\vlc.exe`.

## Smoke Tests

Local fixture smoke:

```powershell
conda run -n audio-separator python scripts\smoke_http_stream.py --port 47801 --max-windows 3
```

URL ingestion smoke:

```powershell
conda run -n audio-separator python scripts\smoke_http_stream.py --port 47802 --max-windows 3 --url "<authorized-media-url>"
```

Both smoke tests verify that `/stream.wav` returns a WAV header plus PCM payload.

## Notes

- The stream is audio-only.
- Processed media output is not written to disk.
- `yt-dlp` is used only to resolve remote media URLs.
- FFmpeg decodes into PCM chunks.
- The inference pipeline emits processed hop chunks with online equal-power crossfade.
- `/status` exposes live diagnostics as JSON.
- On normal pipeline completion, the CLI waits for the HTTP client to drain
  queued audio before shutting the server down. Override with
  `--drain-timeout-seconds` if needed.
