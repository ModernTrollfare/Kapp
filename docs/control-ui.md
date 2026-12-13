# Local Control UI

The control surface is a web frontend for the muxed karaoke stream. In V2, its
source lives under `frontend/`. Electron is the supported desktop owner: it
serves packaged assets through `app://kapp`, owns backend lifecycle, and talks
to Python through authenticated loopback APIs. The Python static-page route is
retained only as a developer browser path.

## Run

```powershell
conda run -n audio-separator python -m karaoke_app.control_server --open-browser
```

The server prints the control URL, usually:

```text
http://127.0.0.1:47900/
```

Electron shell mode:

```powershell
npm run electron
```

Electron uses upstream source resolver defaults. The Debug panel supports stable
and nightly component updates. Use media you are authorized to process.

The Electron window shows a loading screen until `/api/app/status` reports that
the backend model is warm and ready. Paste a media URL, choose `Cleaned` or
`Original`, and start playback. The page plays the localhost MPEG-TS stream
through mpegts.js in the embedded browser player. Use the plus button to add
more songs and `Next` to stop the current stream and advance to the next queued
song.

The browser player is vendored locally from `mpegts.js@1.8.0` under
`vendor/mpegts/1.8.0/`; the control page does not depend on a CDN at runtime.
The control page itself is served from static files under `frontend/`, while
Python owns only local file serving plus the JSON control APIs.

VLC remains available through developer paths as a fallback, but the V2
user-facing app path is the Electron-hosted browser player.

The playback-audio choice is owned by the control UI and persists through song
changes. When mpegts.js exposes both muxed audio tracks, the compact `Original
vocal` toggle switches between cleaned and original audio while playback continues.
The selected mode is also applied when a stream session starts, including
queued songs reached through `Next` or automatic queue advance.
Automatic queue advance waits for the browser to acknowledge that its final
MSE buffer has played through; backend mux EOF alone does not end the visible
playback.

The main page follows the Figma plain A/V layout: the video surface stays on
the left, controls and playlist live in the right sidebar, and diagnostics are
hidden behind the `Debug` pop-up. The app resolves title, performer,
duration, and thumbnail metadata with `yt-dlp` whenever possible without
downloading media. If preview metadata fails, queue items fall back to the URL
and the active item uses a generated thumbnail placeholder until playback
resolution provides richer metadata.

Queue admission requires successful yt-dlp metadata resolution. Unresolved
URLs are rejected without changing the active or pending queue and produce a
dismissible failure toast inside the playlist box. Clearing the pending queue
produces a pale-blue informational toast. A new toast replaces any existing
toast, and toasts dismiss on click or after a short timeout.

The now-playing panel owns browser playback controls below the progress bar.
Pause/resume controls the MSE media element without stopping the backend
session; skip ends the current session and advances the queue.

Lyrics are sourced only from subtitle or automatic-caption tracks exposed by
yt-dlp for the media itself. If no supported caption track exists, the lookup
returns immediately and playback proceeds without lyrics. Runtime queueing and
playback do not call LRCLIB or any other metadata-search fallback.

## API

- `GET /` serves the static control UI shell.
- `GET /static/control.css` and `GET /static/control.js` serve the local page
  assets.
- `GET /api/app/status` returns backend startup/model-warmup readiness.
- `GET /api/session/status` returns idle or active session diagnostics.
- `GET /api/lyrics/current` returns the full in-memory lyrics payload for the
  active song.
- `POST /api/app/shutdown` gracefully stops the active session and backend.
- `POST /api/session/start` starts one muxed video stream session.
- `POST /api/session/stop` stops the active session and closes VLC if the UI
  launched it.
- `POST /api/session/complete` acknowledges browser playback completion and
  advances to the next queued item after backend EOF.
- `POST /api/queue/add` appends a URL to the pending playlist queue.
- `POST /api/queue/skip` stops the current session and starts the next queued
  item, if any.
- `POST /api/queue/clear` clears pending items without stopping the current
  playback session.
- `POST /api/preferences` stores playback preferences such as selected audio
  mode and VLC fullscreen launch behavior.

Queue/current item summaries include a `lyrics` object with status, source,
lookup latency, and booleans such as `hasSyncedLyrics`. They intentionally do
not include full lyric text, so a large queue does not bloat the polling status
payload. Full synced/plain lyrics are returned only from `/api/lyrics/current`.
Session diagnostics also expose `lyrics_status`, `lyrics_lookup_latency_ms`,
and the provider-specific miss/error details.

`POST /api/preferences` accepts `lyricsEnabled`. The frontend uses that flag to
show or hide the lyrics overlay while keeping lyrics lookup available for the
active session.

The UI supports one active session at a time plus a linear pending queue.
Electron is the normal user-facing runtime because closing its app window is a
reliable shutdown signal for the backend and media subprocesses. Plain browser
mode remains useful for development.

## Smoke Test

Offline UI and metadata-contract smoke:

```powershell
conda run -n audio-separator python scripts\smoke_control_ui_offline.py
```

Full pipeline smoke requiring an authorized media URL:

```powershell
conda run -n audio-separator python scripts\smoke_control_server.py --port 47901 --max-windows 3 --url "<authorized-media-url>"
```

The historical LRCLIB benchmark remains a developer utility only; it is not
called by the application runtime.

```powershell
conda run -n audio-separator python scripts\benchmark_lrclib_lyrics.py --runs 3
```

The smoke test starts the control server, verifies the HTML and idle status,
starts a guarded stream with `launchVlc=false`, queues a second guarded item,
skips into it, waits for processed windows, and stops the session.

## Manual V2 Acceptance

- Start the Electron shell.
- Confirm the loading screen stays visible until model warmup completes.
- Paste `"<authorized-media-url>"` and start playback.
- Confirm browser playback starts with video and cleaned audio.
- Switch to `Original`, then back to `Cleaned`, and confirm audio-track
  switching remains in the control UI.
- Add another URL to the queue, click `Next`, and confirm playback advances.
- Confirm selected audio mode persists across the song change.
- Confirm title, performer, duration, and thumbnail appear when available.
- Confirm debug statistics are hidden from the main page and available in the
  dismissible debug pop-up.
- Close the Electron window and confirm backend/media subprocesses terminate.
- Confirm no generated source or processed media artifact is written to disk.
