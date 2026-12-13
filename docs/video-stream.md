# Video Passthrough With Processed Audio

Milestone 5 adds a URL-only muxed stream that combines copied video with
processed instrumental audio.

The default `ytdlp-pipe` path transports the selected video-only and audio-only
formats through memory pipes into FFmpeg. It does not use the low-resolution
progressive format or expose expiring direct media URLs to FFmpeg.

## Run

```powershell
conda run -n audio-separator python -m karaoke_app.video_stream_cli --url "<authorized-media-url>"
```

The CLI prints:

- stream URL, usually `http://127.0.0.1:47810/stream.ts`
- status URL, usually `http://127.0.0.1:47810/status`
- periodic diagnostics for mux state, inference timing, output bytes, and underruns

The control UI plays the MPEG-TS stream in-browser with mpegts.js. The stream
includes two audio tracks. The control UI chooses which track is muxed first and
marked as the default for the session: cleaned/no-vocal audio or the original
vocal mix. During playback, the control UI switches exposed browser audio
tracks from the `Playback Audio` dropdown. VLC remains available as a fallback
and launches fullscreen by default when started by the app.

The app serves a pinned local copy of `mpegts.js@1.8.0` from
`/vendor/mpegts/1.8.0/mpegts.js`.

## VLC Launch

```powershell
conda run -n audio-separator python -m karaoke_app.video_stream_cli --url "<authorized-media-url>" --launch-vlc
```

## Smoke Test

```powershell
conda run -n audio-separator python scripts\smoke_video_stream.py --port 47811 --max-windows 3 --read-bytes 1880 --url "<authorized-media-url>"
```

The smoke test verifies that `/stream.ts` returns MPEG-TS packet framing and
that `/status` reports processed windows with zero underruns.

## Current Behavior

- `yt-dlp` resolves separate streams:
  - best audio-only stream for original audio and ML processing
  - H.264 MP4 video-only stream at or below the configured video height cap, default `1080p`, for passthrough
- The resolver excludes manifest- or fragment-backed formats (including HLS/m3u8
  and MPEG-DASH segmented protocols). The linear pipe path accepts only direct,
  non-segmented media representations.
- Separate yt-dlp processes transport the selected video and audio formats to
  FFmpeg through stdin and Windows named pipes; no media files are created.
- FFmpeg decodes the audio stream into PCM chunks for the existing inference pipeline.
- The first processed audio chunk is prebuffered before muxing begins.
- FFmpeg muxes copied video plus two AAC audio tracks to MPEG-TS:
  - processed instrumental audio from the ML pipeline
  - original source audio
- Cleaned audio is always track 0 and original audio is always track 1; the
  browser applies the persisted audio preference.
- The browser UI consumes `/stream.ts` through mpegts.js.
- The browser UI uses the media element `audioTracks` collection to switch
  between muxed tracks when the browser/player exposes them.
- The processed-audio pipe is the single realtime clock. FFmpeg does not apply
  `-re` to the yt-dlp video pipe because double pacing can starve the muxer.
- The control server owns one persistent inference child process. It loads and
  warms the model before backend readiness, then serves every queued session
  through an in-memory request pipe so the hot model is reused across songs.
- Lyrics use only caption metadata exposed by yt-dlp. Missing captions do not
  trigger an external lyrics search or add fallback latency to startup.
- The decoded PCM input queue defaults large enough to absorb a full short-form
  VOD source, avoiding network decode backpressure while preserving FIFO order.
- The shared decoder fans raw 48 kHz stereo PCM to both the separator and the
  original-audio mux input. This avoids probing compressed MP4 audio through a
  Windows named pipe while retaining one network audio download.
- FFmpeg input-pipe connection is asynchronous during startup. The first
  cleaned window and both audio writers are made ready before waiting for video
  acceptance, so a large MP4 video probe cannot block ML prebuffering.
- A named-pipe writer's first write waits for FFmpeg's bounded connection event
  instead of treating an in-progress asynchronous connection as a failure.
- Backend EOF does not advance the queue until the browser reports that its MSE
  buffer has played through. This prevents the final buffered seconds from being
  discarded when a song or stream download completes.
- On normal pipeline completion, the CLI waits for the HTTP client to drain
  queued transport-stream bytes before shutting the server down. Override with
  `--drain-timeout-seconds` if needed.
- The TS stream endpoint sends CORS headers so the control page can consume it
  from a different localhost port via mpegts.js.
- No persistent processed media files are written.
- Playback is linear only; no seeking.
- Local MP3 remains audio-only for now.
