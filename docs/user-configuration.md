# User configuration

Kapp creates a complete, editable `config.json` on first launch:

- Windows: `%APPDATA%\Kapp\config.json`
- macOS: `~/Library/Application Support/Kapp/config.json`

The exact native directory is selected by Electron, so the same packaged code
works on both platforms. In Kapp, open **Debug Statistics** and choose
**Show config file** to reveal the active file. Fully restart Kapp after editing
non-playback settings. Playback preferences changed in the UI are written back
to this file automatically.

The generated file is the authoritative setting inventory. It includes valid
enumerated values and notes alongside the editable values. Unknown keys,
missing settings, invalid types, and unsafe relationships such as a maximum
context below the baseline stop backend startup with a diagnostic rather than
being silently ignored.

## Settings

| Section | Setting | Default | Purpose |
| --- | --- | --- | --- |
| `inference` | `adaptiveEnabled` | `true` | Enable adaptive inference. |
| `inference` | `maximumContextSeconds` | `20.0` | Maximum adaptive context. |
| `inference` | `baselineWindowSeconds` | `2.0` | Startup and fallback window. |
| `inference` | `fixedOverlapSeconds` | `1.0` | Fixed reconstruction overlap. |
| `inference` | `provider` | `auto` | `auto`, `dml`, `coreml`, or `cpu`. |
| `inference` | `warningThresholdMs` | `750.0` | Slow-inference warning threshold. |
| `inference` | `failureThresholdMs` | `1000.0` | Underrun/failure threshold. |
| `playback` | `audioMode` | `cleaned` | Default `cleaned` or `original` audio. |
| `playback` | `vlcFullscreen` | `true` | Open VLC fullscreen by default. |
| `playback` | `randomPlayback` | `false` | Randomize queued playback. |
| `playback` | `lyricsEnabled` | `true` | Show lyrics when available. |
| `video` | `maximumHeight` | `1080` | Highest selected video resolution. |
| `video` | `realtimeInput` | `false` | Pace media input in realtime. |
| `video` | `mediaInputMode` | `ytdlp-pipe` | `ytdlp-pipe` or `direct` ingestion. |
| `audio` | `cleanedBitrate` | `192k` | Encoded processed-audio bitrate. |
| `audio` | `originalBitrate` | `192k` | Encoded original-audio bitrate. |
| `audio` | `pipeLeadSeconds` | `1.0` | Target processed-audio writer lead. |
| `audio` | `vocalRemovalModel` | `strong` | `strong` uses Inst HQ 3; `standard` uses KARA 2. Requires a full restart. |
| `streaming` | `inputQueueChunks` | `4096` | Decoded PCM queue capacity. |
| `streaming` | `outputQueueChunks` | `64` | Transport-stream output capacity. |
| `streaming` | `audioPipeQueueChunks` | `8` | Cleaned-audio writer queue capacity. |
| `streaming` | `audioSourceQueueChunks` | `512` | Shared source queue capacity. |
| `streaming` | `ffmpegInputQueuePackets` | `4096` | FFmpeg input packet queue capacity. |
| `streaming` | `consumerTimeoutSeconds` | `45.0` | PCM consumer timeout. |
| `streaming` | `mediaStartTimeoutSeconds` | `45.0` | Media startup timeout. |
| `streaming` | `muxerShutdownTimeoutSeconds` | `15.0` | Extra graceful-shutdown allowance after any queued realtime-paced audio duration has drained. |
| `updates` | `ytDlpEnabled` | `true` | Permit managed yt-dlp updates. |
| `updates` | `ytDlpChannel` | `nightly` | Use `nightly` or `stable` updates. |

Exact model filenames, sample rate, executable paths, local API port/token,
debug window limits, and process-containment behavior are implementation or
security settings and intentionally are not user-configurable. Users select the
stable `strong` or `standard` vocal-removal label instead of a filename. Theme
and sidebar layout are renderer-local preferences stored by Electron and are
also intentionally separate from deployment configuration.

## Override precedence

The configuration file supplies packaged defaults. Deployment environment
variables override the corresponding file values when present:

- `KARAOKE_ADAPTIVE_INFERENCE=0`
- `KARAOKE_ADAPTIVE_MAX_CONTEXT_SECONDS=<seconds>`
- `KARAOKE_DISABLE_YTDLP_UPDATES=1`

This permits managed deployments while keeping `config.json` usable for normal
Windows and macOS installations.
