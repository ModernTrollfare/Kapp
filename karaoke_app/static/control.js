const $ = (id) => document.getElementById(id);
    const statePill = $("statePill");
    const startBtn = $("startBtn");
    const queueBtn = $("queueBtn");
    const skipBtn = $("skipBtn");
    const stopBtn = $("stopBtn");
    const clearQueueBtn = $("clearQueueBtn");
    const debugBtn = $("debugBtn");
    const debugFloatBtn = $("debugFloatBtn");
    const debugBackdrop = $("debugBackdrop");
    const debugCloseBtn = $("debugCloseBtn");
    const audioMode = $("audioMode");
    const cleanedAudioBtn = $("cleanedAudioBtn");
    const originalAudioBtn = $("originalAudioBtn");
    const vlcFullscreen = $("vlcFullscreen");
    const browserPlayer = $("browserPlayer");
    const playerRetryBtn = $("playerRetryBtn");
    let syncingPreferences = false;
    let tsPlayer = null;
    let currentPlayerUrl = "";
    let audioTrackRetryTimer = null;
    let latestStatus = null;

    browserPlayer.addEventListener("loadedmetadata", () => {
      selectBrowserAudioTrack(audioMode.value, false);
    });
    browserPlayer.addEventListener("canplay", () => {
      selectBrowserAudioTrack(audioMode.value, false);
    });

    startBtn.addEventListener("click", async () => {
      startBtn.disabled = true;
      try {
        await postJson("/api/session/start", currentPayload());
      } catch (error) {
        $("error").textContent = String(error);
      }
      await refreshStatus();
    });

    queueBtn.addEventListener("click", async () => {
      queueBtn.disabled = true;
      try {
        await postJson("/api/queue/add", currentPayload());
      } catch (error) {
        $("error").textContent = String(error);
      }
      queueBtn.disabled = false;
      await refreshStatus();
    });

    skipBtn.addEventListener("click", async () => {
      skipBtn.disabled = true;
      try {
        await postJson("/api/queue/skip", {});
      } catch (error) {
        $("error").textContent = String(error);
      }
      await refreshStatus();
    });

    stopBtn.addEventListener("click", async () => {
      stopBtn.disabled = true;
      try {
        await postJson("/api/session/stop", {});
      } catch (error) {
        $("error").textContent = String(error);
      }
      await refreshStatus();
    });

    clearQueueBtn.addEventListener("click", async () => {
      clearQueueBtn.disabled = true;
      try {
        await postJson("/api/queue/clear", {});
      } catch (error) {
        $("error").textContent = String(error);
      }
      clearQueueBtn.disabled = false;
      await refreshStatus();
    });

    playerRetryBtn.addEventListener("click", () => {
      const url = $("streamUrl").textContent;
      if (url && url !== "-") {
        attachBrowserPlayer(url, true);
      }
    });

    cleanedAudioBtn.addEventListener("click", () => setAudioMode("cleaned", true));
    originalAudioBtn.addEventListener("click", () => setAudioMode("original", true));
    audioMode.addEventListener("change", savePreferences);
    vlcFullscreen.addEventListener("change", savePreferences);
    debugBtn.addEventListener("click", openDebug);
    debugFloatBtn.addEventListener("click", openDebug);
    debugCloseBtn.addEventListener("click", closeDebug);
    debugBackdrop.addEventListener("click", (event) => {
      if (event.target === debugBackdrop) closeDebug();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeDebug();
    });

    function openDebug() {
      debugBackdrop.classList.add("open");
      debugCloseBtn.focus();
    }

    function closeDebug() {
      debugBackdrop.classList.remove("open");
    }

    function setAudioMode(mode, persist) {
      audioMode.value = mode;
      renderAudioButtons(mode);
      if (persist) {
        savePreferences();
      }
    }

    async function savePreferences() {
      if (syncingPreferences) return;
      const selectedAudioMode = audioMode.value;
      try {
        await postJson("/api/preferences", {
          audioMode: selectedAudioMode,
          vlcFullscreen: vlcFullscreen.checked
        });
      } catch (error) {
        $("error").textContent = String(error);
      }
      selectBrowserAudioTrack(selectedAudioMode, true);
      await refreshStatus();
    }

    function currentPayload() {
      return {
        url: $("urlInput").value.trim(),
        launchVlc: $("launchVlc").checked,
        audioMode: audioMode.value,
        vlcFullscreen: vlcFullscreen.checked
      };
    }

    async function postJson(url, body) {
      const response = await fetch(url, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body)
      });
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data.error || `Request failed: ${response.status}`);
      }
      return data;
    }

    async function refreshStatus() {
      try {
        const response = await fetch("/api/session/status", {cache: "no-store"});
        render(await response.json());
      } catch (error) {
        $("error").textContent = String(error);
        setState("error", false);
      }
    }

    function render(data) {
      latestStatus = data;
      const active = Boolean(data.active);
      const session = data.session || {};
      const state = session.state || "idle";
      const current = enrichCurrent(data.current, session);
      setState(state, active);
      renderNowPlaying(current, session, active);
      renderDebug(session);
      syncPreferenceControls(data.preferences || {});
      renderQueue(data.queue || []);
      syncBrowserPlayer(active, session.stream_url || "", state);
      if (active) {
        selectBrowserAudioTrack((data.preferences || {}).audioMode || audioMode.value, false);
      }
      startBtn.disabled = active;
      stopBtn.disabled = !active;
      skipBtn.disabled = !active && (!data.queue || data.queue.length === 0);
      clearQueueBtn.disabled = !data.queue || data.queue.length === 0;
    }

    function enrichCurrent(current, session) {
      if (!current) return null;
      return {
        ...current,
        title: session.source_title || current.title,
        performer: session.source_performer || current.performer,
        thumbnailUrl: session.source_thumbnail_url || current.thumbnailUrl,
        duration: session.source_duration_seconds || current.duration
      };
    }

    function renderNowPlaying(current, session, active) {
      const title = current && current.title ? current.title : (active ? session.source_title : "No song loaded");
      const performer = current && current.performer ? current.performer : (active ? session.source_performer : "Paste a URL to begin");
      $("nowTitle").textContent = title || "Resolving media...";
      $("nowPerformer").textContent = performer || (current ? current.url : "Paste a URL to begin");
      const duration = current && current.duration ? current.duration : session.source_duration_seconds;
      $("duration").textContent = formatClock(duration);
      const elapsed = session.output_frames && session.sampleRate ? session.output_frames / session.sampleRate : 0;
      $("elapsedTime").textContent = formatClock(elapsed);
      const progress = duration && elapsed ? Math.min(100, Math.max(0, elapsed / duration * 100)) : 0;
      $("progressFill").style.width = `${progress}%`;
      renderArtwork(current && current.thumbnailUrl, title);
    }

    function renderArtwork(thumbnailUrl, title) {
      const artwork = $("artwork");
      artwork.textContent = "";
      if (thumbnailUrl) {
        const img = document.createElement("img");
        img.src = thumbnailUrl;
        img.alt = title ? `${title} thumbnail` : "Current media thumbnail";
        img.referrerPolicy = "no-referrer";
        img.onerror = () => renderArtwork(null, title);
        artwork.appendChild(img);
        return;
      }
      artwork.textContent = initialsFor(title || "Karaoke");
    }

    function renderDebug(session) {
      $("sourceTitle").textContent = session.source_title || "-";
      $("debugDuration").textContent = formatSeconds(session.source_duration_seconds);
      $("windows").textContent = session.processed_windows ?? 0;
      $("underruns").textContent = session.underrun_count ?? 0;
      $("lastInference").textContent = formatMs(session.last_inference_latency_ms);
      $("avgInference").textContent = formatMs(session.average_inference_latency_ms);
      $("outQueue").textContent = session.outputQueueDepth ?? session.output_queue_depth ?? 0;
      $("inQueue").textContent = session.input_queue_depth ?? 0;
      $("muxer").textContent = session.muxer_state || "-";
      $("formats").textContent = formatFormats(session);
      $("tracks").textContent = formatTracks(session);
      $("model").textContent = formatModel(session);
      $("resolve").textContent = formatMs(session.resolve_latency_ms);
      $("warmup").textContent = formatMs(session.warmup_latency_ms);
      $("bytes").textContent = session.output_bytes ?? 0;
      $("warnings").textContent = `${session.warning_count ?? 0} / ${session.hard_failure_count ?? 0}`;
      $("streamUrl").textContent = session.stream_url || "-";
      $("statusUrl").textContent = session.statusUrl || "-";
      $("error").textContent = session.error || "-";
    }

    function setState(state, active) {
      statePill.textContent = active ? state : "Idle";
      statePill.className = "status-pill";
      if (state === "error") statePill.classList.add("error");
      else if (active) statePill.classList.add("running");
    }

    function formatMs(value) {
      return Number.isFinite(value) && value > 0 ? `${value.toFixed(1)} ms` : "-";
    }

    function formatSeconds(value) {
      return Number.isFinite(value) && value > 0 ? `${value.toFixed(1)} s` : "-";
    }

    function formatClock(value) {
      if (!Number.isFinite(value) || value <= 0) return "-";
      const total = Math.floor(value);
      const minutes = Math.floor(total / 60);
      const seconds = String(total % 60).padStart(2, "0");
      return `${minutes}:${seconds}`;
    }

    function formatFormats(session) {
      const audio = session.resolved_audio_format || "-";
      const video = session.resolved_video_format || "-";
      return `a:${audio} v:${video}`;
    }

    function formatTracks(session) {
      const count = session.audio_track_count || 0;
      if (!count) return "-";
      return session.original_audio_track_enabled ? `${count} (cleaned first, original second)` : String(count);
    }

    function formatModel(session) {
      const model = session.model_name || "-";
      const providers = Array.isArray(session.providers) && session.providers.length ? ` (${session.providers.join(", ")})` : "";
      return `${model}${providers}`;
    }

    function syncPreferenceControls(preferences) {
      syncingPreferences = true;
      audioMode.value = preferences.audioMode || "cleaned";
      vlcFullscreen.checked = preferences.vlcFullscreen !== false;
      renderAudioButtons(audioMode.value);
      syncingPreferences = false;
    }

    function renderAudioButtons(mode) {
      cleanedAudioBtn.classList.toggle("active", mode !== "original");
      originalAudioBtn.classList.toggle("active", mode === "original");
    }

    function syncBrowserPlayer(active, streamUrl, state) {
      if (!active || !streamUrl || state === "finished" || state === "error") {
        if (!active || state === "finished" || state === "error") {
          detachBrowserPlayer();
        }
        if (state === "error") {
          setPlayerStatus("Browser player stopped because the stream errored.");
        } else if (!active) {
          setPlayerStatus("Browser player idle.");
        }
        return;
      }
      if (streamUrl !== currentPlayerUrl) {
        attachBrowserPlayer(streamUrl, false);
      }
    }

    function attachBrowserPlayer(streamUrl, force) {
      if (!force && currentPlayerUrl === streamUrl && tsPlayer) return;
      detachBrowserPlayer();
      currentPlayerUrl = streamUrl;
      if (!window.mpegts || !mpegts.isSupported()) {
        setPlayerStatus("mpegts.js is not available in this browser. Use VLC fallback.");
        return;
      }
      tsPlayer = mpegts.createPlayer({
        type: "mpegts",
        isLive: true,
        url: streamUrl
      }, {
        enableWorker: false,
        audioTrack: trackIndexForMode(audioMode.value),
        lazyLoad: false,
        stashInitialSize: 384 * 1024
      });
      tsPlayer.on(mpegts.Events.ERROR, (type, detail) => {
        setPlayerStatus(`Browser player error: ${type} ${detail || ""}`.trim());
      });
      tsPlayer.on(mpegts.Events.MEDIA_INFO, (mediaInfo) => {
        const tracks = getMpegTsAudioTracks();
        const count = tracks ? tracks.length : 0;
        console.info("mpegts media info", mediaInfo, "audioTracks", tracks);
        if (count >= 2) {
          selectBrowserAudioTrack(audioMode.value, false);
        } else {
          scheduleAudioTrackSelection(audioMode.value, false, 6);
        }
      });
      tsPlayer.attachMediaElement(browserPlayer);
      tsPlayer.load();
      setPlayerStatus(`Browser player connected: ${streamUrl}`);
      scheduleAudioTrackSelection(audioMode.value, false, 12);
      playBrowserPlayer();
    }

    function playBrowserPlayer() {
      browserPlayer.play().catch(() => {
        setPlayerStatus("Browser player is ready. Press play in the video controls.");
      });
    }

    function selectBrowserAudioTrack(mode, showUnavailable) {
      const tracks = getMpegTsAudioTracks();
      if (!tracks || typeof tracks.length !== "number") {
        if (showUnavailable) {
          scheduleAudioTrackSelection(mode, true, 12);
        }
        return false;
      }
      if (tracks.length < 2) {
        if (showUnavailable) {
          scheduleAudioTrackSelection(mode, true, 12);
        }
        return false;
      }
      clearAudioTrackRetry();
      const selectedIndex = trackIndexForMode(mode);
      const switched = typeof tsPlayer.setAudioTrack === "function"
        ? tsPlayer.setAudioTrack(selectedIndex)
        : false;
      if (!switched) {
        if (showUnavailable) {
          setPlayerStatus("The MPEG-TS player could not switch audio tracks yet.");
        }
        return false;
      }
      setPlayerStatus(`Playback audio switched to ${mode === "original" ? "original vocals" : "cleaned / no vocals"}.`);
      return true;
    }

    function getMpegTsAudioTracks() {
      if (!tsPlayer) return null;
      const directTracks = tsPlayer.audioTracks;
      if (directTracks && typeof directTracks.length === "number" && directTracks.length > 0) {
        return directTracks;
      }
      const mediaInfoTracks = tsPlayer.mediaInfo && tsPlayer.mediaInfo.audioTracks;
      return mediaInfoTracks || directTracks;
    }

    function scheduleAudioTrackSelection(mode, showUnavailable, attemptsRemaining) {
      clearAudioTrackRetry();
      if (!tsPlayer || attemptsRemaining <= 0) {
        if (showUnavailable) {
          const tracks = getMpegTsAudioTracks();
          const count = tracks && typeof tracks.length === "number" ? tracks.length : 0;
          setPlayerStatus(`The MPEG-TS player has not exposed both audio tracks yet (${count} visible).`);
        }
        return;
      }
      if (showUnavailable) {
        setPlayerStatus("Waiting for MPEG-TS audio tracks to be discovered...");
      }
      audioTrackRetryTimer = window.setTimeout(() => {
        audioTrackRetryTimer = null;
        if (!selectBrowserAudioTrack(mode, false)) {
          scheduleAudioTrackSelection(mode, showUnavailable, attemptsRemaining - 1);
        }
      }, 250);
    }

    function clearAudioTrackRetry() {
      if (audioTrackRetryTimer) {
        window.clearTimeout(audioTrackRetryTimer);
        audioTrackRetryTimer = null;
      }
    }

    function trackIndexForMode(mode) {
      return mode === "original" ? 1 : 0;
    }

    function detachBrowserPlayer() {
      clearAudioTrackRetry();
      if (tsPlayer) {
        try {
          tsPlayer.unload();
          tsPlayer.detachMediaElement();
          tsPlayer.destroy();
        } catch (error) {
          console.warn(error);
        }
      }
      tsPlayer = null;
      currentPlayerUrl = "";
      browserPlayer.removeAttribute("src");
      browserPlayer.load();
    }

    function setPlayerStatus(message) {
      $("playerStatus").textContent = message;
    }

    function renderQueue(queue) {
      $("queueCount").textContent = `${queue.length} queued`;
      $("queueList").innerHTML = "";
      for (const item of queue) {
        const li = document.createElement("li");
        li.className = "queue-item";
        const title = item.title || item.url || `Queued item #${item.id}`;
        const performer = item.performer || item.url || "";
        li.innerHTML = `<div class="queue-title">${escapeHtml(title)}</div><div class="queue-meta">#${item.id}${performer ? " - " + escapeHtml(performer) : ""}</div>`;
        $("queueList").appendChild(li);
      }
      if (queue.length === 0) {
        const li = document.createElement("li");
        li.className = "queue-empty";
        li.textContent = "No pending songs.";
        $("queueList").appendChild(li);
      }
    }

    function initialsFor(value) {
      const parts = String(value || "K").trim().split(/\s+/).filter(Boolean);
      return (parts[0]?.[0] || "K").toUpperCase() + (parts[1]?.[0] || "").toUpperCase();
    }

    function escapeHtml(value) {
      return String(value).replace(/[&<>"']/g, (char) => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
      }[char]));
    }

    refreshStatus();
    setInterval(refreshStatus, 1000);