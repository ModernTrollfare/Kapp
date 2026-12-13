"""Offline smoke checks for the local control UI shell and metadata contracts."""

from __future__ import annotations

from pathlib import Path
import json
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke_app import control_server
from karaoke_app import lyrics as lyrics_module
from karaoke_app.components import YtDlpComponentManager
from karaoke_app.stream_output import TransportStreamState
from karaoke_app.video_stream_cli import MuxerAudioWriter, RealtimeAudioPacer, finalize_pipeline_error

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def main() -> None:
    assert_control_html()
    assert_control_http_routes()
    assert_queue_add_auto_starts_when_idle()
    assert_queue_auto_advances_after_finished_session()
    assert_finished_session_with_empty_queue_returns_idle()
    assert_terminal_stream_error_is_not_rewritten_as_finished()
    assert_post_output_teardown_error_does_not_restart_track()
    assert_realtime_audio_backlog_extends_drain_timeout()
    assert_current_track_reload()
    assert_failed_pipeline_restarts_current_track()
    assert_running_pipeline_error_restarts_current_track()
    assert_pipeline_supervisor_thread_restarts()
    assert_failed_pipeline_exhaustion_advances_queue()
    assert_failed_pipeline_exhaustion_preserves_current_without_queue()
    assert_reload_start_failure_reenters_recovery()
    assert_user_action_cancels_pending_pipeline_retry()
    assert_random_preference_and_queue_selection()
    assert_remove_single_queued_item()
    assert_queue_metadata_preview()
    assert_queue_metadata_fallback()
    assert_youtube_url_canonicalization()
    assert_active_metadata_overrides_preview()
    assert_youtube_caption_conversion()
    assert_control_stream_disconnect_policy()
    print("CONTROL_UI_OFFLINE_SMOKE true")


def assert_control_html() -> None:
    html = (FRONTEND_DIR / "control.html").read_text(encoding="utf-8")
    css = (FRONTEND_DIR / "control.css").read_text(encoding="utf-8")
    js = (FRONTEND_DIR / "control.js").read_text(encoding="utf-8")
    electron_js = (PROJECT_ROOT / "electron" / "main.cjs").read_text(encoding="utf-8")
    required = [
        "app-shell",
        "browserPlayer",
        "lyricsOverlay",
        "lyricsToggle",
        "originalVocalToggle",
        "pauseBtn",
        "reloadBtn",
        "themeBtn",
        "debugBackdrop",
        "nowTitle",
        "nowTitleText",
        "nowPerformer",
        "artwork",
        "queueList",
        "playlistToast",
        "playerToast",
        "sidebarToggle",
        "playbackSidebar",
    ]
    missing = [item for item in required if item not in html]
    if missing:
        raise RuntimeError(f"Control HTML is missing expected fragments: {missing}")
    if "modal-backdrop" not in css:
        raise RuntimeError("Control CSS is missing the debug modal styling.")
    if "selectBrowserAudioTrack" not in js:
        raise RuntimeError("Control JS is missing browser audio-track switching.")
    if "fetchCurrentLyrics" not in js or "parseLrc" not in js:
        raise RuntimeError("Control JS is missing lyrics fetching/rendering.")
    if 'id="audioOnlyArtwork"' not in html or 'id="audioOnlyBackdrop"' not in html:
        raise RuntimeError("Playback pane should include the audio-only artwork layer.")
    if (
        ".audio-only-backdrop" not in css
        or "background-size: clamp(260px, 34vmin, 440px)" not in css
        or "filter: blur(96px)" not in css
    ):
        raise RuntimeError("Audio-only artwork should render a fixed-size blurred thumbnail bloom.")
    if "width: clamp(260px, 34vmin, 420px)" not in css:
        raise RuntimeError("Audio-only foreground thumbnail should stay smaller than the playback pane.")
    if ".lyrics-overlay" not in css or "z-index: 30" not in css:
        raise RuntimeError("Lyrics overlay should be stacked above the audio-only artwork layer.")
    if ".audio-only-artwork" not in css or "z-index: 10" not in css:
        raise RuntimeError("Audio-only artwork layer should have an explicit lower z-index than lyrics.")
    if "renderPlaybackArtwork(current, session, active)" not in js or "hasVideoComponent(session)" not in js:
        raise RuntimeError("Control JS should toggle audio-only artwork based on video availability.")
    if "requestVideoFrameCallback" not in js or "firstVideoFrameUrl" not in js:
        raise RuntimeError("Video cover should remain until the browser presents its first frame.")
    if 'class="playback-cover-spinner"' not in html or ".audio-only-artwork.loading" not in css:
        raise RuntimeError("Playback cover should show a spinner while media is preparing.")
    if "transition: opacity 260ms ease" not in css:
        raise RuntimeError("Playback cover should crossfade after the first video frame.")
    if 'id="loadingTitle">Preparing Karaoke<' not in html or 'id="loadingMessage">Starting Up<' not in html:
        raise RuntimeError("Loading page should use the requested startup copy.")
    if '"Shutting down Karaoke", "Cleaning Up"' not in js:
        raise RuntimeError("Control JS should use the requested shutdown copy.")
    forbidden_loading_copy = [
        "Starting backend",
        "warming the vocal separation model",
        "Backend state",
        "Waiting for backend",
        "Backend failed while warming",
    ]
    found_forbidden = [item for item in forbidden_loading_copy if item in html or item in js]
    if found_forbidden:
        raise RuntimeError(f"Loading UI should not expose internal startup details: {found_forbidden}")
    if '"Segoe UI Variable", "Segoe UI", -apple-system' not in css:
        raise RuntimeError("Control CSS should use the native Windows/macOS system font stack.")
    if "⏭" not in html:
        raise RuntimeError("Skip-next button should use a transparent glyph instead of a black image asset.")
    if "⚙" not in html:
        raise RuntimeError("Debug affordance should use a transparent glyph instead of a black image asset.")
    if "/static/icons/next-track.png" in html or "/static/icons/debug-bug.png" in html:
        raise RuntimeError("Icon buttons should not embed the black-background PNG assets.")
    if ">Clear queue<" not in html:
        raise RuntimeError("Clear button should be labeled 'Clear queue'.")
    if 'class="grid" id="metrics"' in html:
        raise RuntimeError("Debug metrics should not use the old always-visible grid shell.")
    if 'id="currentItem"' in html:
        raise RuntimeError("Queue UI should not render the old raw currentItem URL block.")
    if 'id="startBtn"' in html or 'id="stopBtn"' in html:
        raise RuntimeError("Start/Stop buttons should not appear in the main sidebar.")
    if 'id="debugStopBtn"' not in html:
        raise RuntimeError("Debug modal should keep a developer stop-session control.")
    if 'id="debugBtn" class="debug-affordance"' not in html:
        raise RuntimeError("Debug button should use the de-emphasized support affordance class.")
    if ".debug-affordance" not in css or "right: 32px;" not in css or "bottom: 10px;" not in css:
        raise RuntimeError("Debug affordance should be styled at the bottom-right of the sidebar.")
    if 'class="player-status-row"' in html or "player-status-row" in css:
        raise RuntimeError("Player status/reconnect chrome should not appear over the playback pane.")
    if html.find('id="playerStatus"') < html.find('id="debugBackdrop"'):
        raise RuntimeError("Player status should be inside the debug modal.")
    if html.find('id="playerRetryBtn"') < html.find('id="debugBackdrop"'):
        raise RuntimeError("Player reconnect control should be inside the debug modal.")
    if 'id="statePill"' in html or "status-pill" in css:
        raise RuntimeError("Idle/session status pill should not appear on the main page.")
    if html.find('id="sessionState"') < html.find('id="debugBackdrop"'):
        raise RuntimeError("Session state should be inside the debug modal.")
    if 'id="randomToggle"' not in html:
        raise RuntimeError("Random playback toggle should be present.")
    if 'id="lyricsToggle"' not in html:
        raise RuntimeError("Lyrics display toggle should be present.")
    if 'id="originalVocalToggle"' not in html or 'class="mode-toggles"' not in html:
        raise RuntimeError("Original vocal should use the compact toggle row.")
    if 'id="pauseBtn"' not in html or "browserPlayer.pause()" not in js:
        raise RuntimeError("Now-playing controls should include browser playback pause/resume.")
    if 'id="reloadBtn"' not in html or 'postJson("/api/session/reload"' not in js:
        raise RuntimeError("Now-playing controls should include current-track reload.")
    if "&#x27F2;" not in html or 'reloadBtn.textContent = "\\u27F2"' not in js:
        raise RuntimeError("Current-track reload should use the requested counterclockwise arrow glyph.")
    if 'id="themeBtn"' not in html or "&#x23FE;" not in html or ".theme-glyph" not in css:
        raise RuntimeError("Sidebar should include the mirrored dark-appearance glyph.")
    if "THEME_STORAGE_KEY" not in js or "window.localStorage.setItem" not in js:
        raise RuntimeError("Appearance preference should persist in the frontend.")
    if "body.dark-mode" not in css:
        raise RuntimeError("Control UI should define a dark appearance palette.")
    if "left: 69px;" not in css or "left: 143px;" not in css or "left: 217px;" not in css:
        raise RuntimeError("Pause, skip, and reload controls should use evenly spaced centers.")
    if "TITLE_MARQUEE_HOLD_MS = 10000" not in js or "TITLE_MARQUEE_PIXELS_PER_SECOND" not in js:
        raise RuntimeError("Long now-playing titles should use a held, constant-speed marquee.")
    if "nowTitleText.animate" not in js or "iterations: Infinity" not in js:
        raise RuntimeError("Long now-playing titles should travel in both directions continuously.")
    if "left: 84px;" not in css:
        raise RuntimeError("Now-playing thumbnail should be centered on the 320px sidebar.")
    if 'background: url("./assets/placeholder-note.svg") center / contain no-repeat;' not in css:
        raise RuntimeError("Placeholder artwork should use the borderless music-note asset.")
    if "body.dark-mode .artwork.placeholder::before" not in css or "filter: brightness(1.4)" not in css:
        raise RuntimeError("Placeholder artwork should have a dark appearance treatment.")
    navigation_guards = ["installNavigationGuards", "will-navigate", "will-redirect", "before-input-event"]
    missing_guards = [guard for guard in navigation_guards if guard not in electron_js]
    if missing_guards or 'setWindowOpenHandler(() => ({action: "deny"}))' not in electron_js:
        raise RuntimeError(f"Electron navigation guards are incomplete: {missing_guards}")
    if "devTools: !app.isPackaged" not in electron_js:
        raise RuntimeError("Electron should disable DevTools in packaged builds only.")
    if "width:fit-content" not in electron_js or "main.has-progress" not in electron_js:
        raise RuntimeError("Startup and teardown status content should center on the full window.")
    if 'mainClass = hasProgress ? " class=\\"has-progress\\"" : ""' not in electron_js:
        raise RuntimeError("First-time setup should retain its wider progress layout.")
    if 'showStartupLoading("Shutting down Karaoke", "Cleaning Up")' not in electron_js:
        raise RuntimeError("Teardown should use the same full-window centered system page.")
    if "function loadTransientPage(url)" not in electron_js or "isNavigationAbort(error)" not in electron_js:
        raise RuntimeError("Transient Electron pages must tolerate intentionally aborted replacement navigations.")
    if 'error?.code === "ERR_ABORTED"' not in electron_js or "error?.errno === -3" not in electron_js:
        raise RuntimeError("Electron ERR_ABORTED/-3 must not fail application startup.")
    if "PLAYBACK_START_TIMEOUT_MS" not in js or "PLAYBACK_START_PROGRESS_SECONDS" not in js:
        raise RuntimeError("Browser playback should detect a stationary startup and retry once.")
    if "completion.completionAccepted === false" not in js:
        raise RuntimeError("Frontend must retry completion acknowledgements rejected before successful EOF.")
    if "|| !session.stream_drained" not in js:
        raise RuntimeError("Frontend must not clear a completed track before its transport stream drains.")
    if "autoRetryAttemptedItemId" not in js:
        raise RuntimeError("Playback startup retries should be bounded per queue item.")
    if "mediaReadyUrl !== streamUrl" not in js or "HTMLMediaElement.HAVE_CURRENT_DATA" not in js:
        raise RuntimeError("Playback startup retries must not restart a pipeline that is still prebuffering media.")
    if "backendRecoveryActive" not in js or "renderNotice(data.notice)" not in js:
        raise RuntimeError("Frontend should follow backend pipeline recovery and surface exhausted retries.")
    if "positiveFiniteNumber(browserPlayer.duration" not in js:
        raise RuntimeError("Mobile progress snapshots should preserve a known duration while MSE reports zero or NaN.")
    if 'player_client=' in electron_js:
        raise RuntimeError("Electron must not hard-code a service-specific client override.")
    if 'id="ytDlpChannel"' not in html or 'value="nightly"' not in html or 'value="stable"' not in html:
        raise RuntimeError("Debug should expose stable and nightly yt-dlp update channels.")
    debug_top_row = html.split('class="debug-top-row"', 1)[1].split('class="debug-actions"', 1)[0]
    debug_action_row = html.split('class="debug-actions"', 1)[1].split('</div>', 1)[0]
    if (
        'id="ytDlpChannel"' not in debug_top_row
        or 'id="vocalRemovalModel"' not in debug_top_row
        or 'id="debugCloseBtn"' not in debug_top_row
    ):
        raise RuntimeError("Debug top row should contain update channel, vocal model, and close controls.")
    if 'class="debug-action"' in debug_top_row or 'id="ytDlpChannel"' in debug_action_row:
        raise RuntimeError("Debug action buttons should occupy their own second row below the channel selector.")
    if '.debug-top-row' not in css or 'grid-template-columns: minmax(0, 1fr) auto auto 34px;' not in css:
        raise RuntimeError("Debug top row should keep its close control pinned at the top-right.")
    if 'postJson("/api/components/yt-dlp/channel"' not in js:
        raise RuntimeError("The yt-dlp channel selector should persist through the backend API.")
    if (
        'postJson("/api/config/vocal-removal-model"' not in js
        or 'id="configRestartNotice"' not in html
        or "Fully restart Kapp before the new model will be used." not in js
    ):
        raise RuntimeError("Vocal model changes should persist and present an explicit restart-required notice.")
    if "thumbnailUrl: current.thumbnailUrl || session.source_thumbnail_url" not in js:
        raise RuntimeError("Current queue-item artwork should not be overridden by stale session metadata.")
    if "if (currentPlayerUrl) detachBrowserPlayer();" not in js:
        raise RuntimeError("Frontend should detach the failed MSE player while a replacement stream is pending.")
    if ".player-toast" not in css or "showPlayerRecoveryToast()" not in js:
        raise RuntimeError("A recovered mid-playback pipeline should show a toast over the player.")
    if "backendRecoveryAttempt > 0" not in js or "pipelineRecoveryToastPending" not in js:
        raise RuntimeError("Player recovery toast must be gated on backend pipeline recovery.")
    if "showPlayerRecoveryInProgressToast()" not in js or ".player-toast.recovering" not in css:
        raise RuntimeError("Interrupted playback should show a persistent recovery toast.")
    if 'class="player-toast-spinner"' not in html or "@keyframes player-toast-spin" not in css:
        raise RuntimeError("The in-progress recovery toast should include a visible spinner.")
    recovery_toast_function = js.split("function showPlayerRecoveryInProgressToast()", 1)[1].split(
        "function dismissPlayerToast()", 1
    )[0]
    if "setTimeout" in recovery_toast_function:
        raise RuntimeError("The in-progress recovery toast should remain until recovery or dismissal.")
    if ".app-shell.sidebar-hidden" not in css or "grid-template-columns: minmax(0, 1fr) 0;" not in css:
        raise RuntimeError("Hiding the sidebar should release its grid column to the player.")
    sidebar_toggle_css = css.split(".sidebar-toggle {", 1)[1].split("}", 1)[0]
    if "top: 10px;" not in sidebar_toggle_css or "right: 10px;" not in sidebar_toggle_css:
        raise RuntimeError("The sidebar toggle should remain fixed at the top-right corner.")
    if "width: 36px;" not in sidebar_toggle_css or "height: 36px;" not in sidebar_toggle_css:
        raise RuntimeError("The sidebar toggle should remain square.")
    if "SIDEBAR_STORAGE_KEY" not in js or "initializeSidebar()" not in js:
        raise RuntimeError("Sidebar visibility should persist between app launches.")
    if 'sidebarToggle.setAttribute("aria-expanded", String(!hidden))' not in js:
        raise RuntimeError("Sidebar toggle should expose its expanded state to assistive technology.")
    if '"\\u21A4" : "\\u21A6"' not in js:
        raise RuntimeError("The sidebar toggle should use panel-edge arrow glyphs.")
    if 'id="cleanedAudioBtn"' in html or 'id="originalAudioBtn"' in html:
        raise RuntimeError("The old large segmented vocal controls should be removed.")
    if 'randomPlayback' not in js:
        raise RuntimeError("Control JS should persist the random playback preference.")
    if 'lyricsEnabled' not in js:
        raise RuntimeError("Control JS should persist the lyrics display preference.")
    if '[aria-pressed="true"] .switch' not in css:
        raise RuntimeError("Random toggle should have an enabled switch state.")
    if ".url-add button:hover" not in css or "background: transparent;" not in css:
        raise RuntimeError("Queue add button should be neutral by default and highlighted on hover.")
    if 'className = "queue-remove"' not in js or 'postJson("/api/queue/remove"' not in js:
        raise RuntimeError("Queue rows should provide the single-track removal control.")
    if ".queue-remove:hover" not in css:
        raise RuntimeError("Queue removal control should have a visible hover state.")
    if 'class="queue-add-spinner"' not in html or "@keyframes queue-spinner" not in css:
        raise RuntimeError("Queue add control should show a spinner while metadata resolves.")
    if "queueRequestInFlight" not in js or "setQueueResolving(true)" not in js:
        raise RuntimeError("Queue add control should retain its resolving state across status polling.")
    if ".url-add button.resolving:hover" not in css or "box-shadow: none;" not in css:
        raise RuntimeError("Queue add spinner should not retain the add button hover treatment.")


def assert_control_http_routes() -> None:
    manager = control_server.SessionManager()
    queued_item = manager.make_item({"url": "https://example.test/remove"}, resolve_preview=False)
    manager.queue = [queued_item]
    with tempfile.TemporaryDirectory(prefix="kapp-control-smoke-") as temp_dir:
        config_path = Path(temp_dir) / "config.json"
        config_path.write_text(
            (PROJECT_ROOT / "packaging" / "default-config.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        components = YtDlpComponentManager(None, Path(temp_dir), updates_enabled=False)
        assert_equal(components.snapshot().get("channel"), "nightly", "default yt-dlp channel")
        args = SimpleNamespace(
            packaged=False,
            ffmpeg="ffmpeg.exe",
            ffprobe="ffprobe.exe",
            models_dir=PROJECT_ROOT / "models",
            model="UVR-MDX-NET-Inst_HQ_3.onnx",
            vocal_removal_model="strong",
            config=config_path,
        )
        server = control_server.ControlHttpServer(("127.0.0.1", 0), manager, args, components)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            base_url = f"http://{host}:{port}"
            status = get_bytes(f"{base_url}/api/session/status")
            if b'"active": false' not in status:
                raise RuntimeError(f"Expected idle status JSON. Got: {status!r}")
            lyrics = get_bytes(f"{base_url}/api/lyrics/current")
            if b'"status": "idle"' not in lyrics:
                raise RuntimeError(f"Expected idle lyrics JSON. Got: {lyrics!r}")
            removed = post_json(f"{base_url}/api/queue/remove", {"id": queued_item.id})
            if removed.get("queue") or removed.get("message") != "Track removed from queue.":
                raise RuntimeError(f"Expected queue removal endpoint to remove one pending item. Got: {removed}")
            channel = post_json(f"{base_url}/api/components/yt-dlp/channel", {"channel": "stable"})
            assert_equal(channel.get("channel"), "stable", "selected yt-dlp channel")
            vocal_model = post_json(f"{base_url}/api/config/vocal-removal-model", {"model": "standard"})
            assert_equal(vocal_model.get("vocalRemovalModel"), "standard", "selected vocal removal model")
            assert_equal(vocal_model.get("restartRequired"), True, "vocal removal restart requirement")
            persisted_config = control_server.load_app_config(config_path)
            assert_equal(
                persisted_config["audio"]["vocalRemovalModel"],
                "standard",
                "persisted vocal removal model",
            )
            reloaded_components = YtDlpComponentManager(None, Path(temp_dir), updates_enabled=False)
            assert_equal(reloaded_components.snapshot().get("channel"), "stable", "persisted yt-dlp channel")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)


def assert_queue_metadata_preview() -> None:
    original_loader = control_server.load_ytdlp_json
    try:
        control_server.load_ytdlp_json = fake_ytdlp_json  # type: ignore[assignment]
        manager = control_server.SessionManager()
        manager.session = DummyRunningSession()
        status = manager.add_to_queue({"url": "https://example.test/video"})
    finally:
        control_server.load_ytdlp_json = original_loader  # type: ignore[assignment]

    queue = status.get("queue") or []
    if len(queue) != 1:
        raise RuntimeError(f"Expected one queued item. Status: {status}")
    item = queue[0]
    assert_equal(item.get("title"), "Preview Title", "preview title")
    assert_equal(item.get("performer"), "Preview Artist", "preview performer")
    assert_equal(item.get("thumbnailUrl"), "https://example.test/thumb.jpg", "preview thumbnail")
    assert_equal(item.get("duration"), 123.0, "preview duration")
    lyrics = item.get("lyrics") or {}
    if not isinstance(lyrics, dict) or lyrics.get("status") != "not_found":
        raise RuntimeError(f"Expected an immediate media-caption miss. Item: {item}")
    assert_equal(lyrics.get("source"), "youtube_captions", "preview lyrics source")
    if "synced_lyrics" in lyrics or "plain_lyrics" in lyrics:
        raise RuntimeError(f"Queue summary should not include full lyric text. Item: {item}")


def assert_queue_metadata_fallback() -> None:
    original_loader = control_server.load_ytdlp_json
    try:
        control_server.load_ytdlp_json = failing_ytdlp_json  # type: ignore[assignment]
        manager = control_server.SessionManager()
        manager.session = DummyRunningSession()
        url = "https://example.test/fallback"
        try:
            manager.add_to_queue({"url": url})
        except control_server.MetadataResolutionError as exc:
            assert_equal(str(exc), "Track not added: Unable to resolve this media URL.", "metadata error")
        else:
            raise RuntimeError("Expected unresolved metadata to reject the queue item.")
    finally:
        control_server.load_ytdlp_json = original_loader  # type: ignore[assignment]
    if manager.queue or manager.current_item is not None:
        raise RuntimeError("Unresolved media must not enter the active or pending queue.")


def assert_youtube_url_canonicalization() -> None:
    manager = control_server.SessionManager()
    cases = [
        (
            "https://www.youtube.com/watch?v=AEVaK0e1kTE&list=RDAMVMAEVaK0e1kTE&start_radio=1&t=12#fragment",
            "https://www.youtube.com/watch?v=AEVaK0e1kTE",
        ),
        (
            "https://music.youtube.com/watch?v=P4SDPyGfxho&list=RDAMVMP4SDPyGfxho&si=share-token",
            "https://www.youtube.com/watch?v=P4SDPyGfxho",
        ),
        (
            "https://youtu.be/a772kuDLGO8?si=share-token&t=30",
            "https://www.youtube.com/watch?v=a772kuDLGO8",
        ),
        (
            "https://example.test/watch?v=unchanged&list=unchanged",
            "https://example.test/watch?v=unchanged&list=unchanged",
        ),
    ]
    for source, expected in cases:
        item = manager.make_item({"url": source}, resolve_preview=False)
        assert_equal(item.payload.get("url"), expected, f"canonical URL for {source}")

    args = control_server.build_video_args({"url": cases[0][0]})
    assert_equal(args.url, cases[0][1], "canonical playback URL")

    observed_preview_urls: list[str] = []
    original_loader = control_server.load_ytdlp_json

    def capturing_loader(
        url: str,
        yt_dlp_path: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        observed_preview_urls.append(url)
        return fake_ytdlp_json(url, yt_dlp_path, timeout_seconds)

    try:
        control_server.load_ytdlp_json = capturing_loader  # type: ignore[assignment]
        preview_manager = control_server.SessionManager()
        preview_manager.session = DummyRunningSession()
        preview_manager.add_to_queue({"url": cases[1][0]})
    finally:
        control_server.load_ytdlp_json = original_loader  # type: ignore[assignment]
    assert_equal(observed_preview_urls, [cases[1][1]], "canonical metadata preview URL")

    rejected = [
        "https://www.youtube.com/playlist?list=PL123",
        "https://music.youtube.com/watch?list=RDAMVM123&start_radio=1",
        "https://youtu.be/?si=share-token",
        "https://www.youtube.com/watch?v=invalid%26list%3DPL123",
    ]
    for source in rejected:
        try:
            manager.make_item({"url": source}, resolve_preview=False)
        except ValueError as exc:
            assert_equal(
                str(exc),
                "YouTube URLs must identify one video with a valid v parameter.",
                "invalid YouTube URL error",
            )
        else:
            raise RuntimeError(f"Expected unsupported YouTube URL to be rejected: {source}")


def assert_active_metadata_overrides_preview() -> None:
    manager = control_server.SessionManager()
    item = manager.make_item({"url": "https://example.test/current"}, resolve_preview=False)
    manager.current_item = item
    manager.last_status = {
        "state": "muxing",
        "source_title": "Resolved Title",
        "source_performer": "Resolved Performer",
        "source_thumbnail_url": "https://example.test/resolved.jpg",
        "source_duration_seconds": 321.0,
        "lyrics_status": "found",
        "lyrics_source": "youtube_captions:en",
        "lyrics_synced": "[00:00.00]Resolved lyric",
        "lyrics_lookup_latency_ms": 12.0,
    }
    current = manager.status()["current"] or {}
    assert_equal(current.get("title"), "Resolved Title", "active title")
    assert_equal(current.get("performer"), "Resolved Performer", "active performer")
    assert_equal(current.get("thumbnailUrl"), "https://example.test/resolved.jpg", "active thumbnail")
    assert_equal(current.get("duration"), 321.0, "active duration")
    lyrics = current.get("lyrics") or {}
    if not isinstance(lyrics, dict) or lyrics.get("hasSyncedLyrics") is not True:
        raise RuntimeError(f"Expected active lyrics summary to override preview lyrics. Current: {current}")
    if "syncedLyrics" in lyrics or "plainLyrics" in lyrics:
        raise RuntimeError(f"Current summary should not include full lyric text. Current: {current}")
    session = manager.status().get("session") or {}
    if isinstance(session, dict) and ("lyrics_synced" in session or "lyrics_plain" in session):
        raise RuntimeError(f"Session status should not include full lyric text. Session: {session}")
    full_lyrics = manager.current_lyrics()
    if full_lyrics.get("synced_lyrics") != "[00:00.00]Resolved lyric":
        raise RuntimeError(f"Expected full lyrics endpoint data. Lyrics: {full_lyrics}")


def assert_youtube_caption_conversion() -> None:
    original_request = lyrics_module.request_caption_text
    try:
        lyrics_module.request_caption_text = fake_caption_text  # type: ignore[assignment]
        result = lyrics_module.fetch_ytdlp_caption_lyrics(
            subtitles={
                "yue-HK": [
                    {
                        "ext": "vtt",
                        "url": "https://example.test/captions.vtt",
                    }
                ],
                "live_chat": [
                    {
                        "ext": "json3",
                        "url": "https://example.test/live-chat.json3",
                    }
                ],
            },
            automatic_captions={},
        )
    finally:
        lyrics_module.request_caption_text = original_request  # type: ignore[assignment]

    if result.status != "found" or result.source != "youtube_captions:yue-HK":
        raise RuntimeError(f"Expected yue-HK YouTube captions to resolve. Result: {result}")
    if "[00:01.00]第一句歌詞" not in (result.synced_lyrics or ""):
        raise RuntimeError(f"Expected VTT captions to be converted to LRC. Result: {result.synced_lyrics}")
    if result.plain_lyrics != "第一句歌詞\n第二句歌詞":
        raise RuntimeError(f"Expected plain caption text to be preserved. Result: {result.plain_lyrics}")


def assert_control_stream_disconnect_policy() -> None:
    args = control_server.build_video_args({"url": "https://example.test/stream"})
    if args.stop_on_client_disconnect is not False:
        raise RuntimeError("Control UI playback should tolerate transient browser stream disconnects.")
    args = control_server.build_video_args(
        {"url": "https://example.test/stream", "stopOnClientDisconnect": True}
    )
    if args.stop_on_client_disconnect is not True:
        raise RuntimeError("Control UI playback should allow explicit stop-on-disconnect override.")


def assert_queue_add_auto_starts_when_idle() -> None:
    manager = control_server.SessionManager()
    started: list[int] = []
    original_loader = control_server.load_ytdlp_json

    def fake_start_item(item: control_server.QueueItem) -> None:
        started.append(item.id)
        manager.current_item = item
        manager.session = DummyRunningSession()
        manager.last_status = {"state": "muxing"}

    manager.start_item_locked = fake_start_item  # type: ignore[method-assign]
    try:
        control_server.load_ytdlp_json = fake_ytdlp_json  # type: ignore[assignment]
        status = manager.add_to_queue({"url": "https://example.test/autostart"})
    finally:
        control_server.load_ytdlp_json = original_loader  # type: ignore[assignment]
    if not started:
        raise RuntimeError("Expected idle queue add to start playback automatically.")
    if status.get("queue"):
        raise RuntimeError(f"Expected auto-started item not to remain pending. Status: {status}")
    current = status.get("current") or {}
    assert_equal(current.get("id"), started[0], "auto-start current item")


def assert_queue_auto_advances_after_finished_session() -> None:
    manager = control_server.SessionManager()
    started: list[int] = []
    finished = manager.make_item({"url": "https://example.test/finished"}, resolve_preview=False)
    next_item = manager.make_item({"url": "https://example.test/next"}, resolve_preview=False)
    later_item = manager.make_item({"url": "https://example.test/later"}, resolve_preview=False)

    def fake_start_item(item: control_server.QueueItem) -> None:
        started.append(item.id)
        manager.current_item = item
        manager.session = DummyRunningSession()
        manager.last_status = {"state": "muxing"}

    manager.current_item = finished
    manager.session = DummyFinishedSession()
    manager.queue = [next_item, later_item]
    manager.start_item_locked = fake_start_item  # type: ignore[method-assign]

    status = manager.status()
    if started:
        raise RuntimeError(f"Expected finished media to wait for browser drain acknowledgement. Started: {started}")
    current = status.get("current") or {}
    assert_equal(current.get("id"), finished.id, "finished current item before acknowledgement")

    status = manager.complete_playback()
    if started != [next_item.id]:
        raise RuntimeError(f"Expected playback acknowledgement to advance the queue. Started: {started}")
    current = status.get("current") or {}
    assert_equal(current.get("id"), next_item.id, "auto-advanced current item")
    assert_equal([item.get("id") for item in status.get("queue") or []], [later_item.id], "auto-advance remainder")


def assert_finished_session_with_empty_queue_returns_idle() -> None:
    manager = control_server.SessionManager()
    finished = manager.make_item({"url": "https://example.test/final"}, resolve_preview=False)
    manager.current_item = finished
    manager.session = DummyWindingDownFinishedSession()

    status = manager.complete_playback()
    assert_equal(status.get("completionAccepted"), True, "winding-down completion acceptance")
    assert_equal(status.get("active"), False, "empty-queue completion active state")
    assert_equal(status.get("current"), None, "empty-queue completion current item")
    assert_equal((status.get("session") or {}).get("state"), "finished", "empty-queue final session state")

    manager.current_item = finished
    manager.session = DummyErrorSession("terminal transport failure")
    rejected = manager.complete_playback()
    assert_equal(rejected.get("completionAccepted"), False, "failed-stream completion rejection")
    assert_equal((rejected.get("current") or {}).get("id"), finished.id, "failed-stream retained item")

    manager.current_item = finished
    manager.session = DummyUndrainedFinishedSession()
    undrained = manager.complete_playback()
    assert_equal(undrained.get("completionAccepted"), False, "undrained completion rejection")
    assert_equal((undrained.get("current") or {}).get("id"), finished.id, "undrained retained item")


def assert_terminal_stream_error_is_not_rewritten_as_finished() -> None:
    state = TransportStreamState(queue_max_chunks=1)
    state.update(state="error", error="terminal failure")
    state.finish(final_state="error")
    snapshot = state.snapshot()
    assert_equal(snapshot.get("state"), "error", "terminal stream state")
    assert_equal(snapshot.get("eof"), True, "terminal stream EOF marker")
    assert_equal(snapshot.get("media_completed"), False, "terminal stream successful-completion marker")


def assert_post_output_teardown_error_does_not_restart_track() -> None:
    state = TransportStreamState(queue_max_chunks=1)
    state.update(media_completed=True)
    finalize_pipeline_error(state, BrokenPipeError("muxer closed during terminal drain"))
    snapshot = state.snapshot()
    assert_equal(snapshot.get("state"), "finished", "post-output teardown state")
    assert_equal(snapshot.get("error"), None, "post-output recoverable error")
    assert_equal(snapshot.get("media_completed"), True, "post-output completion marker")
    if "terminal drain" not in str(snapshot.get("terminal_warning") or ""):
        raise RuntimeError(f"Expected teardown detail in terminal warning. Snapshot: {snapshot}")


def assert_realtime_audio_backlog_extends_drain_timeout() -> None:
    class Sink:
        def __init__(self) -> None:
            self.payload = bytearray()

        def write(self, payload: bytes) -> None:
            self.payload.extend(payload)

    class Runtime:
        def __init__(self) -> None:
            self.audio_sink = Sink()
            self.closed = False

        def close_audio(self) -> None:
            self.closed = True

    args = SimpleNamespace(sample_rate=100)
    runtime = Runtime()
    state = TransportStreamState(queue_max_chunks=4)
    writer = MuxerAudioWriter(
        args,
        runtime,
        state,
        RealtimeAudioPacer(args.sample_rate, 0.0),
        max_chunks=2,
    )
    chunk = bytes(15 * 4)
    writer.start()
    writer.put(chunk)
    writer.put(chunk)
    started_at = time.perf_counter()
    writer.finish(0.01)
    elapsed = time.perf_counter() - started_at
    if elapsed < 0.08:
        raise RuntimeError(f"Expected the realtime audio backlog to drain; elapsed={elapsed:.3f}s")
    assert_equal(bytes(runtime.audio_sink.payload), chunk + chunk, "paced audio drain payload")
    assert_equal(runtime.closed, True, "paced audio sink closure")


def assert_current_track_reload() -> None:
    manager = control_server.SessionManager()
    item = manager.make_item({"url": "https://example.test/reload"}, resolve_preview=False)
    started: list[int] = []

    def fake_close() -> None:
        manager.session = None
        manager.current_item = None

    def fake_start(next_item: control_server.QueueItem) -> None:
        started.append(next_item.id)
        manager.current_item = next_item
        manager.session = DummyRunningSession()
        manager.last_status = {"state": "muxing"}

    manager.current_item = item
    manager.session = DummyRunningSession()
    manager.close_session_locked = fake_close  # type: ignore[method-assign]
    manager.start_item_locked = fake_start  # type: ignore[method-assign]

    status = manager.reload_current()
    assert_equal(started, [item.id], "reloaded item")
    assert_equal((status.get("current") or {}).get("id"), item.id, "current item after reload")
    assert_equal(status.get("message"), "Current track reloaded.", "reload message")


def assert_failed_pipeline_restarts_current_track() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(0.0, 0.0, 0.0))
    item = manager.make_item({"url": "https://example.test/recover"}, resolve_preview=False)
    started: list[int] = []
    manager.current_item = item
    manager.session = DummyErrorSession("Broken pipe")

    def fake_start(next_item: control_server.QueueItem) -> None:
        started.append(next_item.id)
        manager.current_item = next_item
        manager.session = DummyRunningSession(stream_url=f"http://127.0.0.1/{len(started)}/stream.ts")
        manager.last_status = manager.session.snapshot()

    manager.start_item_locked = fake_start  # type: ignore[method-assign]
    manager.supervise_once()
    waiting = manager.status()
    assert_equal((waiting.get("recovery") or {}).get("state"), "retry_waiting", "retry waiting state")
    assert_equal((waiting.get("current") or {}).get("id"), item.id, "retry current item")
    if (waiting.get("session") or {}).get("stream_url"):
        raise RuntimeError("Failed stream URL should be removed while pipeline recovery is waiting.")

    manager.supervise_once()
    status = manager.status()
    assert_equal(started, [item.id], "pipeline retry item")
    assert_equal((status.get("recovery") or {}).get("attempt"), 1, "pipeline retry attempt")
    assert_equal((status.get("recovery") or {}).get("state"), "running", "pipeline retry running state")


def assert_running_pipeline_error_restarts_current_track() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(0.0,))
    item = manager.make_item({"url": "https://example.test/running-error"}, resolve_preview=False)
    failed_session = DummyRunningErrorSession("yt-dlp media fetcher exited before mux media start: [1].")
    manager.current_item = item
    manager.session = failed_session
    started: list[int] = []

    def fake_start(next_item: control_server.QueueItem) -> None:
        started.append(next_item.id)
        manager.current_item = next_item
        manager.session = DummyRunningSession()
        manager.last_status = manager.session.snapshot()

    manager.start_item_locked = fake_start  # type: ignore[method-assign]
    manager.supervise_once()
    waiting = manager.status()
    assert_equal((waiting.get("recovery") or {}).get("state"), "retry_waiting", "running-error retry state")
    assert_equal(failed_session.stopped, True, "running-error session cleanup")
    manager.supervise_once()
    assert_equal(started, [item.id], "running-error retry item")


def assert_pipeline_supervisor_thread_restarts() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(0.0,))
    item = manager.make_item({"url": "https://example.test/threaded-recover"}, resolve_preview=False)
    restarted = threading.Event()
    manager.current_item = item
    manager.session = DummyErrorSession("Broken pipe")

    def fake_start(next_item: control_server.QueueItem) -> None:
        manager.current_item = next_item
        manager.session = DummyRunningSession()
        manager.last_status = manager.session.snapshot()
        restarted.set()

    manager.start_item_locked = fake_start  # type: ignore[method-assign]
    manager.start_supervisor()
    try:
        if not restarted.wait(timeout=2.0):
            raise RuntimeError("Pipeline supervisor thread did not restart a failed session.")
    finally:
        manager.shutdown_supervisor()
    if manager.supervisor_thread is not None:
        raise RuntimeError("Pipeline supervisor thread did not shut down cleanly.")


def assert_failed_pipeline_exhaustion_advances_queue() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(0.0, 0.0, 0.0))
    failed = manager.make_item({"url": "https://example.test/failing"}, resolve_preview=False)
    next_item = manager.make_item({"url": "https://example.test/next"}, resolve_preview=False)
    retry_starts = 0
    manager.current_item = failed
    manager.queue = [next_item]
    manager.session = DummyErrorSession("yt-dlp exited with code 1")

    def fake_start(item: control_server.QueueItem) -> None:
        nonlocal retry_starts
        manager.current_item = item
        if item.id == failed.id:
            retry_starts += 1
            manager.session = DummyErrorSession(f"retry {retry_starts} failed")
        else:
            manager.session = DummyRunningSession()
        manager.last_status = manager.session.snapshot()

    manager.start_item_locked = fake_start  # type: ignore[method-assign]
    for _ in range(8):
        manager.supervise_once()

    status = manager.status()
    assert_equal(retry_starts, 3, "bounded pipeline retry count")
    assert_equal((status.get("current") or {}).get("id"), next_item.id, "queue item after retry exhaustion")
    assert_equal(status.get("queue"), [], "queue after retry exhaustion")
    notice = status.get("notice") or {}
    assert_equal(notice.get("level"), "error", "retry exhaustion notice level")
    if "automatic retries" not in str(notice.get("message") or ""):
        raise RuntimeError(f"Expected a concise exhausted-retry notice. Got: {notice}")


def assert_failed_pipeline_exhaustion_preserves_current_without_queue() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(0.0, 0.0))
    failed = manager.make_item({"url": "https://example.test/unrecoverable"}, resolve_preview=False)
    retry_starts = 0
    manager.current_item = failed
    manager.session = DummyErrorSession("yt-dlp media fetcher exited before mux media start: [1]")

    def fake_start(item: control_server.QueueItem) -> None:
        nonlocal retry_starts
        retry_starts += 1
        manager.current_item = item
        manager.session = DummyErrorSession(f"retry {retry_starts} failed")
        manager.last_status = manager.session.snapshot()

    manager.start_item_locked = fake_start  # type: ignore[method-assign]
    for _ in range(6):
        manager.supervise_once()

    status = manager.status()
    assert_equal(retry_starts, 2, "bounded retry count without a following queue item")
    assert_equal(status.get("active"), True, "failed item remains actionable after exhaustion")
    assert_equal((status.get("current") or {}).get("id"), failed.id, "failed item retained after exhaustion")
    assert_equal((status.get("recovery") or {}).get("state"), "exhausted", "terminal recovery state")
    assert_equal((status.get("recovery") or {}).get("attempt"), 2, "terminal retry attempt")
    session = status.get("session") or {}
    assert_equal(session.get("state"), "error", "terminal session state")
    assert_equal(session.get("stream_url"), "", "terminal failed stream URL")
    assert_equal(session.get("sessionRunning"), False, "terminal running flag")
    notice = status.get("notice") or {}
    if "Use Reload" not in str(notice.get("message") or ""):
        raise RuntimeError(f"Expected terminal recovery notice to offer Reload. Got: {notice}")

    stopped = manager.stop()
    assert_equal(stopped.get("current"), None, "current item after stopping terminal failure")
    assert_equal((stopped.get("recovery") or {}).get("state"), "idle", "recovery after terminal stop")
    assert_equal((stopped.get("session") or {}).get("state"), "idle", "session after terminal stop")


def assert_reload_start_failure_reenters_recovery() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(60.0, 120.0))
    item = manager.make_item({"url": "https://example.test/reload-failure"}, resolve_preview=False)
    manager.current_item = item
    manager.session = DummyRunningSession()

    def fake_close() -> None:
        manager.session = None
        manager.current_item = None

    def failing_start(next_item: control_server.QueueItem) -> None:
        raise RuntimeError("yt-dlp failed during reload startup")

    manager.close_session_locked = fake_close  # type: ignore[method-assign]
    manager.start_item_locked = failing_start  # type: ignore[method-assign]

    status = manager.reload_current()
    assert_equal((status.get("current") or {}).get("id"), item.id, "current item after failed reload startup")
    assert_equal((status.get("recovery") or {}).get("state"), "retry_waiting", "failed reload recovery state")
    assert_equal((status.get("recovery") or {}).get("attempt"), 1, "failed reload retry attempt")
    assert_equal((status.get("session") or {}).get("stream_url"), "", "failed reload stream URL")
    if "automatic recovery" not in str(status.get("message") or ""):
        raise RuntimeError(f"Expected failed reload to report automatic recovery. Status: {status}")


def assert_user_action_cancels_pending_pipeline_retry() -> None:
    manager = control_server.SessionManager(retry_delays_seconds=(60.0,))
    failed = manager.make_item({"url": "https://example.test/failing"}, resolve_preview=False)
    next_item = manager.make_item({"url": "https://example.test/next"}, resolve_preview=False)
    started: list[int] = []
    manager.current_item = failed
    manager.queue = [next_item]
    manager.session = DummyErrorSession("Broken pipe")

    def fake_start(item: control_server.QueueItem) -> None:
        started.append(item.id)
        manager.current_item = item
        manager.session = DummyRunningSession()
        manager.last_status = manager.session.snapshot()

    manager.start_item_locked = fake_start  # type: ignore[method-assign]
    manager.supervise_once()
    manager.skip()
    manager.supervise_once()
    assert_equal(started, [next_item.id], "skip cancels stale pipeline retry")
    assert_equal((manager.status().get("recovery") or {}).get("state"), "idle", "recovery after skip")


def assert_random_preference_and_queue_selection() -> None:
    manager = control_server.SessionManager()
    first = manager.make_item({"url": "https://example.test/one"}, resolve_preview=False)
    second = manager.make_item({"url": "https://example.test/two"}, resolve_preview=False)
    third = manager.make_item({"url": "https://example.test/three"}, resolve_preview=False)
    manager.queue = [first, second, third]

    sequential = manager.pop_next_queue_item_locked()
    assert_equal(sequential.id, first.id, "sequential queue selection")

    status = manager.set_preferences({"randomPlayback": True})
    preferences = status.get("preferences") or {}
    if preferences.get("randomPlayback") is not True:
        raise RuntimeError(f"Expected randomPlayback preference to persist. Status: {status}")

    original_randrange = control_server.random.randrange
    try:
        control_server.random.randrange = lambda upper_bound: 1  # type: ignore[assignment]
        random_item = manager.pop_next_queue_item_locked()
    finally:
        control_server.random.randrange = original_randrange  # type: ignore[assignment]

    assert_equal(random_item.id, third.id, "random queue selection")
    assert_equal([item.id for item in manager.queue], [second.id], "random queue remainder")


def assert_remove_single_queued_item() -> None:
    manager = control_server.SessionManager()
    first = manager.make_item({"url": "https://example.test/one"}, resolve_preview=False)
    second = manager.make_item({"url": "https://example.test/two"}, resolve_preview=False)
    manager.queue = [first, second]

    status = manager.remove_from_queue({"id": first.id})
    assert_equal([item.get("id") for item in status.get("queue") or []], [second.id], "queue after removal")
    assert_equal(status.get("message"), "Track removed from queue.", "queue removal message")

    try:
        manager.remove_from_queue({"id": first.id})
    except ValueError as exc:
        assert_equal(str(exc), "That track is no longer in the queue.", "stale queue removal error")
    else:
        raise RuntimeError("Expected removing a stale queue ID to fail.")


class DummyRunningSession:
    is_running = True

    def __init__(self, stream_url: str = "http://127.0.0.1/stream.ts") -> None:
        self.stream_url = stream_url

    def snapshot(self) -> dict[str, Any]:
        return {"state": "muxing", "stream_url": self.stream_url}

    def stop(self, stop_vlc: bool = True) -> None:
        return


class DummyFinishedSession:
    is_running = False

    def snapshot(self) -> dict[str, Any]:
        return {"state": "finished", "eof": True, "media_completed": True, "stream_drained": True}

    def stop(self, stop_vlc: bool = True) -> None:
        return


class DummyErrorSession:
    is_running = False

    def __init__(self, error: str) -> None:
        self.error = error
        self.stopped = False

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": "finished",
            "eof": True,
            "media_completed": False,
            "error": self.error,
            "stream_url": "http://127.0.0.1/failed/stream.ts",
            "sessionStopped": self.stopped,
        }

    def stop(self, stop_vlc: bool = True) -> None:
        self.stopped = True


class DummyRunningErrorSession(DummyErrorSession):
    is_running = True


class DummyWindingDownFinishedSession(DummyFinishedSession):
    is_running = True


class DummyUndrainedFinishedSession(DummyFinishedSession):
    def snapshot(self) -> dict[str, Any]:
        return super().snapshot() | {"stream_drained": False}


def fake_ytdlp_json(url: str, yt_dlp_path: str | None = None, timeout_seconds: float | None = None) -> dict[str, Any]:
    if timeout_seconds != control_server.PREVIEW_METADATA_TIMEOUT_SECONDS:
        raise RuntimeError(f"Expected preview timeout. Got: {timeout_seconds}")
    return {
        "title": "Preview Title",
        "artist": "Preview Artist",
        "thumbnail": "https://example.test/thumb.jpg",
        "duration": 123,
    }


def failing_ytdlp_json(
    url: str,
    yt_dlp_path: str | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    raise RuntimeError("preview unavailable")


def fake_caption_text(url: str, timeout_seconds: float) -> str:
    if url != "https://example.test/captions.vtt":
        raise RuntimeError(f"Expected selected VTT caption URL. Got: {url}")
    return """WEBVTT

00:00:01.000 --> 00:00:03.000
第一句歌詞

00:00:04.500 --> 00:00:06.000
第二句歌詞
"""


def assert_equal(actual: object, expected: object, label: str) -> None:
    if actual != expected:
        raise RuntimeError(f"Expected {label}={expected!r}, got {actual!r}")


def get_bytes(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=10.0) as response:
        return response.read()


def post_json(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10.0) as response:
        return json.loads(response.read().decode("utf-8"))


if __name__ == "__main__":
    main()
