const $ = (id) => document.getElementById(id);
const queueBtn = $("queueBtn");
const skipBtn = $("skipBtn");
const reloadBtn = $("reloadBtn");
const pauseBtn = $("pauseBtn");
const pauseGlyph = $("pauseGlyph");
const debugStopBtn = $("debugStopBtn");
const clearQueueBtn = $("clearQueueBtn");
const debugBtn = $("debugBtn");
const themeBtn = $("themeBtn");
const debugBackdrop = $("debugBackdrop");
const debugCloseBtn = $("debugCloseBtn");
const audioMode = $("audioMode");
const nowTitleText = $("nowTitleText");
const originalVocalToggle = $("originalVocalToggle");
const vlcFullscreen = $("vlcFullscreen");
const browserPlayer = $("browserPlayer");
const audioOnlyArtwork = $("audioOnlyArtwork");
const audioOnlyBackdrop = $("audioOnlyBackdrop");
const audioOnlyImage = $("audioOnlyImage");
const playerRetryBtn = $("playerRetryBtn");
const loadingScreen = $("loadingScreen");
const loadingTitle = $("loadingTitle");
const loadingMessage = $("loadingMessage");
const randomToggle = $("randomToggle");
const lyricsToggle = $("lyricsToggle");
const lyricsOverlay = $("lyricsOverlay");
const lyricsCurrent = $("lyricsCurrent");
const lyricsNext = $("lyricsNext");
const playlistToast = $("playlistToast");
const playlistToastGlyph = $("playlistToastGlyph");
const playlistToastMessage = $("playlistToastMessage");
const playerToast = $("playerToast");
const playerToastIcon = $("playerToastIcon");
const playerToastMessage = $("playerToastMessage");
const exportDiagnosticsBtn = $("exportDiagnosticsBtn");
const showConfigBtn = $("showConfigBtn");
const thirdPartyBtn = $("thirdPartyBtn");
const ytDlpUpdateBtn = $("ytDlpUpdateBtn");
const ytDlpChannel = $("ytDlpChannel");
const vocalRemovalModel = $("vocalRemovalModel");
const configRestartNotice = $("configRestartNotice");
const appShell = document.querySelector(".app-shell");
const sidebarToggle = $("sidebarToggle");
const sidebarToggleGlyph = $("sidebarToggleGlyph");
const mobilePortalBtn = $("mobilePortalBtn");
const mobilePortalBackdrop = $("mobilePortalBackdrop");
const mobilePortalCloseBtn = $("mobilePortalCloseBtn");
const mobileAdapter = $("mobileAdapter");
const mobilePairingContent = $("mobilePairingContent");
const mobileQrCode = $("mobileQrCode");
const mobilePortalUrl = $("mobilePortalUrl");
const mobilePairingExpiry = $("mobilePairingExpiry");
const mobilePairingError = $("mobilePairingError");

let runtimeConfig = {apiBaseUrl: "", token: ""};

let syncingPreferences = false;
let backendReady = false;
let tsPlayer = null;
let currentPlayerUrl = "";
let audioTrackRetryTimer = null;
let bufferedAutoplayTimer = null;
let currentLyricsKey = "";
let lyricsFetchInFlight = false;
let parsedLyrics = [];
let activeLyricIndex = -1;
let lyricsAnimationFrame = null;
let playbackCompletionUrl = "";
let playlistToastTimer = null;
let queueRequestInFlight = false;
let mediaReadyUrl = "";
let firstVideoFrameUrl = "";
let videoFrameCallbackId = null;
let playbackCoverContext = null;
let reloadInFlight = false;
let activeCurrentItemId = null;
let observedCurrentItemId = null;
let autoRetryAttemptedItemId = null;
let playbackStartupTimer = null;
let playbackStartupUrl = "";
let playbackStartupBaseline = 0;
let playbackProgressObservedUrl = "";
let titleMarqueeAnimation = null;
let titleMarqueeFrame = null;
let backendRecoveryActive = false;
let backendRecoveryAttempt = 0;
let pipelineRecoveryToastPending = false;
let pipelineRecoveryToastShown = false;
let lastNoticeId = 0;
let playerToastTimer = null;
let latestControlState = null;
let latestAppStatus = null;
let mobileStateSignature = "";
let mobileRevision = 0;
let controlCommandQueue = Promise.resolve();
let mobilePairingInfo = null;
let mobileExpiryTimer = null;
const mobileEpoch = crypto.randomUUID();

const PLAYBACK_START_TIMEOUT_MS = 8000;
const PLAYBACK_START_PROGRESS_SECONDS = 0.35;
const THEME_STORAGE_KEY = "karaoke-control-theme";
const SIDEBAR_STORAGE_KEY = "karaoke-control-sidebar-hidden";
const TITLE_MARQUEE_HOLD_MS = 10000;
const TITLE_MARQUEE_PIXELS_PER_SECOND = 14;

browserPlayer.addEventListener("loadedmetadata", () => {
  selectBrowserAudioTrack(audioMode.value, false);
  publishMobileSnapshot(true);
});
browserPlayer.addEventListener("canplay", () => {
  selectBrowserAudioTrack(audioMode.value, false);
  markMediaReady();
  armPlaybackStartupWatchdog(currentPlayerUrl);
  publishMobileSnapshot(true);
});
browserPlayer.addEventListener("ended", () => {
  cancelPlaybackStartupWatchdog();
  acknowledgePlaybackComplete(currentPlayerUrl);
  publishMobileSnapshot(true);
});
browserPlayer.addEventListener("play", () => {
  renderPauseButton();
  if (mediaReadyUrl === currentPlayerUrl) armPlaybackStartupWatchdog(currentPlayerUrl);
  publishMobileSnapshot(true);
});
browserPlayer.addEventListener("pause", () => {
  renderPauseButton();
  cancelPlaybackStartupWatchdog();
  publishMobileSnapshot(true);
});
browserPlayer.addEventListener("waiting", () => publishMobileSnapshot(true));
browserPlayer.addEventListener("error", () => publishMobileSnapshot(true));
browserPlayer.addEventListener("timeupdate", observePlaybackProgress);
playerToast.addEventListener("click", dismissPlayerToast);
sidebarToggle.addEventListener("click", () => {
  setSidebarHidden(!appShell.classList.contains("sidebar-hidden"), true);
});

queueBtn.addEventListener("click", async () => {
  setQueueResolving(true);
  try {
    await queueControlCommand("queue.add", {url: currentPayload().url});
    $("urlInput").value = "";
  } catch (error) {
    $("error").textContent = String(error);
    showPlaylistToast("error", error instanceof Error ? error.message : String(error));
  } finally {
    setQueueResolving(false);
  }
});

skipBtn.addEventListener("click", async () => {
  skipBtn.disabled = true;
  try {
    await queueControlCommand("player.skip", {}, activeCurrentItemId);
  } catch (error) {
    $("error").textContent = String(error);
  }
});

reloadBtn.addEventListener("click", () => {
  void queueControlCommand("player.reload", {}, activeCurrentItemId).catch((error) => {
    $("error").textContent = String(error);
  });
});

debugStopBtn.addEventListener("click", async () => {
  debugStopBtn.disabled = true;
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
    await queueControlCommand("queue.clear");
    showPlaylistToast("info", "Queue cleared successfully.");
  } catch (error) {
    $("error").textContent = String(error);
    showPlaylistToast("error", error instanceof Error ? error.message : String(error));
  }
  clearQueueBtn.disabled = !latestControlState || !latestControlState.queue || latestControlState.queue.length === 0;
});

pauseBtn.addEventListener("click", async () => {
  try {
    await queueControlCommand(browserPlayer.paused ? "player.resume" : "player.pause", {}, activeCurrentItemId);
  } catch (error) {
    $("error").textContent = String(error);
  }
  renderPauseButton();
});
playlistToast.addEventListener("click", dismissPlaylistToast);

playerRetryBtn.addEventListener("click", () => {
  const recovery = latestControlState && latestControlState.recovery || {};
  if (activeCurrentItemId !== null && recovery.state === "exhausted") {
    void queueControlCommand("player.reload", {}, activeCurrentItemId).catch((error) => {
      $("error").textContent = String(error);
    });
    return;
  }
  const url = $("streamUrl").textContent;
  if (url && url !== "-") attachBrowserPlayer(url, true);
});
randomToggle.addEventListener("click", async () => {
  randomToggle.disabled = true;
  const nextEnabled = !isRandomPlaybackEnabled();
  setRandomPlayback(nextEnabled);
  try {
    await queueControlCommand("preferences.setRandomPlayback", {value: nextEnabled});
  } catch (error) {
    setRandomPlayback(!nextEnabled);
    $("error").textContent = String(error);
  }
  randomToggle.disabled = false;
});
lyricsToggle.addEventListener("click", async () => {
  lyricsToggle.disabled = true;
  const nextEnabled = !isLyricsEnabled();
  setLyricsEnabled(nextEnabled);
  try {
    await queueControlCommand("preferences.setLyricsEnabled", {value: nextEnabled});
  } catch (error) {
    setLyricsEnabled(!nextEnabled);
    $("error").textContent = String(error);
  }
  lyricsToggle.disabled = false;
});

originalVocalToggle.addEventListener("click", () => {
  const value = audioMode.value === "original" ? "cleaned" : "original";
  void queueControlCommand("preferences.setAudioMode", {value}).catch((error) => {
    $("error").textContent = String(error);
  });
});
audioMode.addEventListener("change", savePreferences);
vlcFullscreen.addEventListener("change", savePreferences);
debugBtn.addEventListener("click", openDebug);
themeBtn.addEventListener("click", () => setDarkMode(!document.body.classList.contains("dark-mode"), true));
mobilePortalBtn.addEventListener("click", openMobilePortal);
mobilePortalCloseBtn.addEventListener("click", closeMobilePortal);
mobilePortalBackdrop.addEventListener("click", (event) => {
  if (event.target === mobilePortalBackdrop) closeMobilePortal();
});
mobileAdapter.addEventListener("change", () => startMobilePairing(mobileAdapter.value));
debugCloseBtn.addEventListener("click", closeDebug);
debugBackdrop.addEventListener("click", (event) => {
  if (event.target === debugBackdrop) closeDebug();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeDebug();
    closeMobilePortal();
  }
});

if (window.kapp.mobile) {
  window.kapp.mobile.onPairingUpdate((info) => {
    mobilePairingInfo = info;
    renderMobilePairing();
  });
  window.kapp.mobile.onCommand((command) => {
    void handleMobileCommand(command);
  });
}

exportDiagnosticsBtn.addEventListener("click", async () => {
  const result = await window.kapp.exportDiagnostics();
  if (result && result.error) setPlayerStatus("Diagnostics export failed: " + result.error);
});

showConfigBtn.addEventListener("click", async () => {
  try {
    await window.kapp.showConfigFile();
    setPlayerStatus("Configuration changes apply after Kapp is restarted.");
  } catch (error) {
    setPlayerStatus("Could not show configuration: " + error.message);
  }
});

thirdPartyBtn.addEventListener("click", () => window.kapp.openThirdPartyNotices());

ytDlpUpdateBtn.addEventListener("click", async () => {
  ytDlpUpdateBtn.disabled = true;
  try {
    await postJson("/api/components/yt-dlp/check", {});
  } finally {
    window.setTimeout(() => { ytDlpUpdateBtn.disabled = false; }, 1000);
  }
});

ytDlpChannel.addEventListener("change", async () => {
  const previous = latestAppStatus && latestAppStatus.ytDlp && latestAppStatus.ytDlp.channel || "nightly";
  ytDlpChannel.disabled = true;
  ytDlpUpdateBtn.disabled = true;
  try {
    await postJson("/api/components/yt-dlp/channel", {channel: ytDlpChannel.value});
    await refreshAppStatus();
  } catch (error) {
    ytDlpChannel.value = previous;
    $("error").textContent = String(error);
  } finally {
    renderYtDlpStatus(latestAppStatus && latestAppStatus.ytDlp || {});
  }
});

vocalRemovalModel.addEventListener("change", async () => {
  const previous = latestAppStatus && latestAppStatus.vocalRemovalModel || "strong";
  const selected = vocalRemovalModel.value;
  vocalRemovalModel.disabled = true;
  try {
    const status = await postJson("/api/config/vocal-removal-model", {model: selected});
    renderVocalRemovalStatus(status);
    await refreshAppStatus();
  } catch (error) {
    vocalRemovalModel.value = previous;
    $("error").textContent = String(error);
  } finally {
    vocalRemovalModel.disabled = false;
  }
});

function openDebug() {
  debugBackdrop.classList.add("open");
  debugCloseBtn.focus();
}

function closeDebug() {
  debugBackdrop.classList.remove("open");
}

async function openMobilePortal() {
  mobilePortalBackdrop.classList.add("open");
  mobilePairingError.textContent = "";
  mobilePortalCloseBtn.focus();
  try {
    const interfaces = await window.kapp.mobile.interfaces();
    if (!interfaces.length) throw new Error("No active private-network adapter was found.");
    const selected = mobileAdapter.value;
    mobileAdapter.replaceChildren(...interfaces.map((entry) => {
      const option = document.createElement("option");
      option.value = entry.address;
      option.textContent = `${entry.name} - ${entry.address}`;
      return option;
    }));
    if (interfaces.some((entry) => entry.address === selected)) mobileAdapter.value = selected;
    await startMobilePairing(mobileAdapter.value);
  } catch (error) {
    mobilePairingError.textContent = error instanceof Error ? error.message : String(error);
  }
}

function closeMobilePortal() {
  if (!mobilePortalBackdrop.classList.contains("open")) return;
  mobilePortalBackdrop.classList.remove("open");
  window.clearInterval(mobileExpiryTimer);
  mobileExpiryTimer = null;
  if (window.kapp.mobile) void window.kapp.mobile.closePairing();
}

async function startMobilePairing(address) {
  mobilePairingError.textContent = "";
  mobilePairingContent.hidden = true;
  try {
    mobilePairingInfo = await window.kapp.mobile.openPairing(address);
    renderMobilePairing();
  } catch (error) {
    mobilePairingError.textContent = error instanceof Error ? error.message : String(error);
  }
}

function renderMobilePairing() {
  if (!mobilePortalBackdrop.classList.contains("open")) return;
  const pairing = mobilePairingInfo && mobilePairingInfo.pairing;
  mobilePairingContent.hidden = !pairing;
  if (!pairing) return;
  mobileQrCode.src = pairing.qrDataUrl;
  mobilePortalUrl.textContent = pairing.url.replace(/#pair=.*/, "");
  window.clearInterval(mobileExpiryTimer);
  const updateExpiry = () => {
    const seconds = Math.max(0, Math.ceil((Date.parse(pairing.expiresAt) - Date.now()) / 1000));
    mobilePairingExpiry.textContent = `Pairing code refreshes in ${seconds}s`;
  };
  updateExpiry();
  mobileExpiryTimer = window.setInterval(updateExpiry, 1000);
}

function setDarkMode(enabled, persist) {
  document.body.classList.toggle("dark-mode", enabled);
  themeBtn.setAttribute("aria-pressed", String(enabled));
  themeBtn.setAttribute("aria-label", enabled ? "Use light appearance" : "Use dark appearance");
  themeBtn.title = enabled ? "Use light appearance" : "Use dark appearance";
  if (!persist) return;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, enabled ? "dark" : "light");
  } catch (error) {
    console.warn("Could not persist appearance preference.", error);
  }
}

function initializeAppearance() {
  let darkMode = false;
  try {
    darkMode = window.localStorage.getItem(THEME_STORAGE_KEY) === "dark";
  } catch (error) {
    console.warn("Could not read appearance preference.", error);
  }
  setDarkMode(darkMode, false);
  skipBtn.textContent = "\u23ED";
  reloadBtn.textContent = "\u27F2";
}

function initializeSidebar() {
  let hidden = false;
  try {
    hidden = window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === "true";
  } catch (error) {
    console.warn("Sidebar preference could not be read.", error);
  }
  setSidebarHidden(hidden, false);
}

function setSidebarHidden(hidden, persist) {
  appShell.classList.toggle("sidebar-hidden", hidden);
  sidebarToggle.setAttribute("aria-expanded", String(!hidden));
  sidebarToggle.setAttribute("aria-label", hidden ? "Show playback controls" : "Hide playback controls");
  sidebarToggle.title = hidden ? "Show playback controls" : "Hide playback controls";
  sidebarToggleGlyph.textContent = hidden ? "\u21A4" : "\u21A6";
  if (persist) {
    try {
      window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(hidden));
    } catch (error) {
      console.warn("Sidebar preference could not be saved.", error);
    }
  }
  window.setTimeout(scheduleTitleMarquee, 240);
}

function setAudioMode(mode, persist) {
  audioMode.value = mode;
  renderAudioButtons(mode);
  if (persist) savePreferences();
}

async function savePreferences() {
  if (syncingPreferences) return;
  const selectedAudioMode = audioMode.value;
  selectBrowserAudioTrack(selectedAudioMode, true);
  try {
    await postJson("/api/preferences", {
      audioMode: selectedAudioMode,
      vlcFullscreen: vlcFullscreen.checked,
      randomPlayback: isRandomPlaybackEnabled(),
      lyricsEnabled: isLyricsEnabled()
    });
  } catch (error) {
    $("error").textContent = String(error);
  }
  await refreshStatus();
}

function currentPayload() {
  const url = $("urlInput").value.trim();
  if (!url) {
    throw new Error("Enter a media URL first.");
  }
  return {
    url,
    launchVlc: false,
    audioMode: audioMode.value,
    vlcFullscreen: vlcFullscreen.checked,
    randomPlayback: isRandomPlaybackEnabled(),
    lyricsEnabled: isLyricsEnabled()
  };
}

async function postJson(url, body) {
  const response = await fetch(apiUrl(url), {
    method: "POST",
    headers: apiHeaders({"Content-Type": "application/json"}),
    body: JSON.stringify(body)
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed: ${response.status}`);
  return data;
}

async function refreshAppStatus() {
  try {
    const response = await fetch(apiUrl("/api/app/status"), {cache: "no-store", headers: apiHeaders()});
    const app = await response.json();
    backendReady = Boolean(app.ready);
    renderAppStatus(app);
  } catch (error) {
    backendReady = false;
    showLoadingMessage("Preparing Karaoke", "Starting Up");
  }
}

async function refreshStatus() {
  try {
    await refreshAppStatus();
    const response = await fetch(apiUrl("/api/session/status"), {cache: "no-store", headers: apiHeaders()});
    render(await response.json());
  } catch (error) {
    $("error").textContent = String(error);
    setState("error", false);
  }
}

function renderAppStatus(app) {
  latestAppStatus = app;
  $("appState").textContent = app.state || "-";
  renderYtDlpStatus(app.ytDlp || {});
  renderVocalRemovalStatus(app);
  if (app.ready) {
    loadingScreen.classList.add("hidden");
    return;
  }
  if (app.state === "shutting_down") {
    showLoadingMessage("Shutting down Karaoke", "Cleaning Up");
  } else {
    showLoadingMessage("Preparing Karaoke", "Starting Up");
  }
}

function showLoadingMessage(title, message) {
  loadingTitle.textContent = title;
  loadingMessage.textContent = message;
  loadingScreen.classList.remove("hidden");
}

function render(data) {
  latestControlState = data;
  const active = Boolean(data.active);
  const session = data.session || {};
  const state = session.state || "idle";
  const recovery = data.recovery || {};
  const wasBackendRecoveryActive = backendRecoveryActive;
  backendRecoveryActive = recovery.state === "retry_waiting" || recovery.state === "restarting";
  backendRecoveryAttempt = Number(recovery.attempt || 0);
  if (wasBackendRecoveryActive && !backendRecoveryActive && recovery.state !== "running") {
    pipelineRecoveryToastPending = false;
    pipelineRecoveryToastShown = false;
    dismissPlayerToast();
  }
  if (
    backendRecoveryActive
    && currentPlayerUrl
    && Number.isFinite(browserPlayer.currentTime)
    && browserPlayer.currentTime >= PLAYBACK_START_PROGRESS_SECONDS
  ) {
    pipelineRecoveryToastPending = true;
    if (!pipelineRecoveryToastShown) {
      pipelineRecoveryToastShown = true;
      showPlayerRecoveryInProgressToast();
    }
  }
  const current = enrichCurrent(data.current, session);
  const recoverableFailure = recovery.state === "exhausted" && Boolean(current);
  activeCurrentItemId = current && current.id || null;
  if (activeCurrentItemId !== observedCurrentItemId) {
    observedCurrentItemId = activeCurrentItemId;
    autoRetryAttemptedItemId = null;
    pipelineRecoveryToastPending = false;
    pipelineRecoveryToastShown = false;
    dismissPlayerToast();
  }
  setState(state, active);
  renderNowPlaying(current, session, active);
  renderPlaybackArtwork(current, session, active);
  renderDebug(data.app || {}, session, recovery);
  syncPreferenceControls(data.preferences || {});
  syncLyrics(current, session, active, data.preferences || {});
  renderQueue(data.queue || []);
  renderNotice(data.notice);
  syncBrowserPlayer(active, session.stream_url || "", state);
  maybeCompleteFinishedPlayback(active, session.stream_url || "", state, session);
  if (active) selectBrowserAudioTrack((data.preferences || {}).audioMode || audioMode.value, false);
  queueBtn.disabled = !backendReady || queueRequestInFlight;
  debugStopBtn.disabled = !active && !current;
  skipBtn.disabled = !current && (!data.queue || data.queue.length === 0);
  reloadBtn.disabled = !current || reloadInFlight || backendRecoveryActive;
  pauseBtn.disabled = !active || !currentPlayerUrl;
  clearQueueBtn.disabled = !data.queue || data.queue.length === 0;
  playerRetryBtn.textContent = recoverableFailure ? "Restart Track" : "Reconnect Player";
  playerRetryBtn.disabled = recoverableFailure ? false : !currentPlayerUrl;
  publishMobileSnapshot(false);
}

function mobileSnapshot() {
  const data = latestControlState || {};
  const session = data.session || {};
  const current = enrichCurrent(data.current, session);
  const recovery = data.recovery || {state: "idle"};
  const active = Boolean(data.active);
  return {
    epoch: mobileEpoch,
    revision: 0,
    emittedAt: new Date().toISOString(),
    connection: backendReady ? "ready" : "starting",
    active,
    current: current ? {
      id: current.id,
      title: current.title || current.sourceTitle || current.url || "Current track",
      performer: current.performer || current.artist || current.uploader || "Unknown performer",
      thumbnailUrl: current.thumbnailUrl || current.thumbnail_url || "",
      duration: positiveFiniteNumber(current.duration, session.source_duration_seconds, browserPlayer.duration, 0)
    } : null,
    player: {
      phase: mobilePlayerPhase(active, session, recovery),
      paused: browserPlayer.paused,
      ready: Boolean(currentPlayerUrl && browserPlayer.readyState >= HTMLMediaElement.HAVE_METADATA),
      currentTime: finiteNumber(browserPlayer.currentTime, 0),
      duration: positiveFiniteNumber(browserPlayer.duration, current && current.duration, session.source_duration_seconds, 0),
      audioMode: audioMode.value,
      lyricsEnabled: isLyricsEnabled()
    },
    queue: (data.queue || []).map((item) => ({
      id: item.id,
      title: item.title || item.url || "Queued track",
      performer: item.performer || item.artist || item.uploader || "Unknown performer"
    })),
    preferences: {
      audioMode: audioMode.value,
      lyricsEnabled: isLyricsEnabled(),
      randomPlayback: isRandomPlaybackEnabled()
    },
    recovery: {
      state: recovery.state || "idle",
      attempt: Number(recovery.attempt || 0)
    }
  };
}

function mobilePlayerPhase(active, session, recovery) {
  if (["retry_waiting", "restarting"].includes(recovery.state)) return "recovering";
  if (recovery.state === "exhausted") return "error";
  if (!active) return "idle";
  if (browserPlayer.error) return "error";
  if (browserPlayer.ended || session.state === "finished") return "ended";
  if (!currentPlayerUrl || browserPlayer.readyState < HTMLMediaElement.HAVE_METADATA) return "loading";
  if (browserPlayer.paused) return "paused";
  if (browserPlayer.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) return "buffering";
  return "playing";
}

function publishMobileSnapshot(force) {
  if (!window.kapp.mobile || !latestControlState) return;
  const snapshot = mobileSnapshot();
  const signatureCopy = structuredClone(snapshot);
  delete signatureCopy.revision;
  delete signatureCopy.emittedAt;
  delete signatureCopy.player.currentTime;
  const signature = JSON.stringify(signatureCopy);
  if (!force && signature === mobileStateSignature) return;
  mobileStateSignature = signature;
  snapshot.revision = ++mobileRevision;
  void window.kapp.mobile.publishSnapshot(snapshot);
}

function publishMobileClock() {
  if (!window.kapp.mobile || !latestControlState || browserPlayer.paused) return;
  const session = latestControlState.session || {};
  const current = enrichCurrent(latestControlState.current, session);
  window.kapp.mobile.publishClock({
    epoch: mobileEpoch,
    revision: ++mobileRevision,
    emittedAt: new Date().toISOString(),
    currentTime: finiteNumber(browserPlayer.currentTime, 0),
    duration: positiveFiniteNumber(browserPlayer.duration, current && current.duration, session.source_duration_seconds, 0),
    paused: browserPlayer.paused,
    ready: Boolean(currentPlayerUrl && browserPlayer.readyState >= HTMLMediaElement.HAVE_METADATA)
  });
}

async function handleMobileCommand(command) {
  let status = "applied";
  let reason;
  try {
    status = await queueControlCommand(command.type, command.payload || {}, command.expectedTrackId);
  } catch (error) {
    status = "rejected";
    reason = error instanceof Error ? error.message : String(error);
  }
  await window.kapp.mobile.resolveCommand({commandId: command.commandId, status, reason});
  publishMobileSnapshot(true);
}

function queueControlCommand(type, payload = {}, expectedTrackId = null) {
  const task = controlCommandQueue.then(() => executeControlCommand(type, payload, expectedTrackId));
  controlCommandQueue = task.catch(() => {});
  return task;
}

async function executeControlCommand(type, payload = {}, expectedTrackId = null) {
  if (expectedTrackId != null && Number(expectedTrackId) !== Number(activeCurrentItemId)) {
    throw new Error("The active track changed before this command was applied.");
  }
  if (type === "player.pause") {
    if (browserPlayer.paused) return "noop";
    browserPlayer.pause();
  } else if (type === "player.resume") {
    if (!browserPlayer.paused) return "noop";
    await browserPlayer.play();
  } else if (type === "player.skip") {
    await postJson("/api/queue/skip", {});
  } else if (type === "player.reload") {
    if (activeCurrentItemId == null) throw new Error("There is no active track to reload.");
    await reloadCurrentTrack(false);
    return "applied";
  } else if (type === "preferences.setAudioMode") {
    setAudioMode(payload.value, false);
    selectBrowserAudioTrack(payload.value, true);
    await updatePreferencesFromCommand({audioMode: payload.value});
  } else if (type === "preferences.setLyricsEnabled") {
    await updatePreferencesFromCommand({lyricsEnabled: payload.value});
  } else if (type === "preferences.setRandomPlayback") {
    await updatePreferencesFromCommand({randomPlayback: payload.value});
  } else if (type === "queue.add") {
    await postJson("/api/queue/add", {
      url: payload.url,
      launchVlc: false,
      audioMode: audioMode.value,
      vlcFullscreen: vlcFullscreen.checked,
      randomPlayback: isRandomPlaybackEnabled(),
      lyricsEnabled: isLyricsEnabled()
    });
  } else if (type === "queue.remove") {
    await postJson("/api/queue/remove", {id: payload.id});
  } else if (type === "queue.clear") {
    await postJson("/api/queue/clear", {});
  } else {
    throw new Error("Unsupported control command.");
  }
  await refreshStatus();
  return "applied";
}

async function updatePreferencesFromCommand(values) {
  const next = {
    audioMode: values.audioMode || audioMode.value,
    vlcFullscreen: vlcFullscreen.checked,
    randomPlayback: values.randomPlayback ?? isRandomPlaybackEnabled(),
    lyricsEnabled: values.lyricsEnabled ?? isLyricsEnabled()
  };
  await postJson("/api/preferences", next);
  setAudioMode(next.audioMode, false);
  setRandomPlayback(next.randomPlayback);
  setLyricsEnabled(next.lyricsEnabled);
}

function finiteNumber(...values) {
  for (const value of values) {
    if (value === null || value === undefined || value === "") continue;
    const number = Number(value);
    if (Number.isFinite(number)) return number;
  }
  return 0;
}

function positiveFiniteNumber(...values) {
  for (const value of values) {
    if (value === null || value === undefined || value === "") continue;
    const number = Number(value);
    if (Number.isFinite(number) && number > 0) return number;
  }
  return 0;
}

function renderNotice(notice) {
  if (!notice || !notice.id || notice.id === lastNoticeId) return;
  lastNoticeId = notice.id;
  showPlaylistToast(notice.level === "info" ? "info" : "error", notice.message || "Playback failed.");
}

function showPlayerRecoveryToast() {
  dismissPlayerToast();
  playerToastIcon.textContent = "i";
  playerToastMessage.textContent = "Playback was interrupted and recovered automatically.";
  playerToast.classList.add("visible");
  playerToast.setAttribute("aria-hidden", "false");
  playerToastTimer = window.setTimeout(dismissPlayerToast, 4800);
}

function showPlayerRecoveryInProgressToast() {
  dismissPlayerToast();
  playerToastIcon.innerHTML = "&times;";
  playerToastMessage.textContent = "Playback was interrupted. Retrying now...";
  playerToast.classList.add("visible", "recovering");
  playerToast.setAttribute("aria-hidden", "false");
}

function dismissPlayerToast() {
  if (playerToastTimer) window.clearTimeout(playerToastTimer);
  playerToastTimer = null;
  playerToast.classList.remove("visible", "recovering");
  playerToast.setAttribute("aria-hidden", "true");
}

function enrichCurrent(current, session) {
  if (!current) return null;
  return {
    ...current,
    title: session.source_title || current.title,
    performer: session.source_performer || current.performer,
    // Preview artwork belongs to the queue item immediately; session metadata can
    // briefly still describe the previous item while a replacement starts.
    thumbnailUrl: current.thumbnailUrl || session.source_thumbnail_url,
    duration: session.source_duration_seconds || current.duration
  };
}

function renderNowPlaying(current, session, active) {
  const title = current && current.title ? current.title : (active ? session.source_title : "No song loaded");
  const performer = current && current.performer ? current.performer : (active ? session.source_performer : "Paste a URL to begin");
  setNowPlayingTitle(title || "Resolving media...");
  $("nowPerformer").textContent = performer || (current ? current.url : "Paste a URL to begin");
  const duration = current && current.duration ? current.duration : session.source_duration_seconds;
  $("duration").textContent = formatClock(duration);
  const elapsed = playbackElapsedSeconds(session, active);
  $("elapsedTime").textContent = formatClock(elapsed);
  const progress = duration && elapsed ? Math.min(100, Math.max(0, elapsed / duration * 100)) : 0;
  $("progressFill").style.width = `${progress}%`;
  renderArtwork(current && current.thumbnailUrl, title);
}

function showPlaylistToast(kind, message) {
  dismissPlaylistToast();
  playlistToast.classList.toggle("info", kind === "info");
  playlistToast.classList.add("visible");
  playlistToastGlyph.innerHTML = kind === "info" ? "i" : "&times;";
  playlistToastMessage.textContent = message;
  playlistToast.setAttribute("aria-hidden", "false");
  playlistToastTimer = window.setTimeout(dismissPlaylistToast, 4200);
}

function setQueueResolving(resolving) {
  queueRequestInFlight = resolving;
  queueBtn.classList.toggle("resolving", resolving);
  queueBtn.disabled = resolving || !backendReady;
  queueBtn.setAttribute("aria-busy", String(resolving));
  queueBtn.setAttribute("aria-label", resolving ? "Resolving track" : "Add to queue");
  queueBtn.title = resolving ? "Resolving track" : "Add to queue";
}

function dismissPlaylistToast() {
  if (playlistToastTimer) window.clearTimeout(playlistToastTimer);
  playlistToastTimer = null;
  playlistToast.classList.remove("visible", "info");
  playlistToast.setAttribute("aria-hidden", "true");
}

function playbackElapsedSeconds(session, active) {
  if (active && browserPlayer && Number.isFinite(browserPlayer.currentTime)) {
    return Math.max(0, browserPlayer.currentTime);
  }
  return session.output_frames && session.sampleRate ? session.output_frames / session.sampleRate : 0;
}

function renderArtwork(thumbnailUrl, title) {
  const artwork = $("artwork");
  artwork.textContent = "";
  artwork.classList.toggle("placeholder", !thumbnailUrl);
  if (thumbnailUrl) {
    const img = document.createElement("img");
    img.src = thumbnailUrl;
    img.alt = title ? `${title} thumbnail` : "Current media thumbnail";
    img.referrerPolicy = "no-referrer";
    img.onerror = () => renderArtwork(null, title);
    artwork.appendChild(img);
    return;
  }
}

function renderPlaybackArtwork(current, session, active) {
  playbackCoverContext = {current, session, active};
  const streamUrl = session.stream_url || "";
  const hasVideo = hasVideoComponent(session);
  const shouldShow = active && (!hasVideo || firstVideoFrameUrl !== streamUrl);
  const isLoading = shouldShow && (!streamUrl || mediaReadyUrl !== streamUrl);
  audioOnlyArtwork.classList.toggle("hidden", !shouldShow);
  audioOnlyArtwork.classList.toggle("loading", isLoading);
  if (!shouldShow) return;

  const title = current && current.title || session.source_title || "Current audio";
  const thumbnailUrl = current && current.thumbnailUrl || session.source_thumbnail_url || "./assets/placeholder-note.svg";
  audioOnlyBackdrop.style.setProperty("--audio-artwork-url", `url("${escapeCssUrl(thumbnailUrl)}")`);
  audioOnlyImage.src = thumbnailUrl;
  audioOnlyImage.alt = `${title} thumbnail`;
  audioOnlyImage.referrerPolicy = "no-referrer";
  audioOnlyImage.onerror = () => {
    if (audioOnlyImage.src.endsWith("/assets/placeholder-note.svg")) return;
    renderPlaybackArtwork(
      {...(current || {}), thumbnailUrl: "./assets/placeholder-note.svg"},
      session,
      active
    );
  };
}

function hasVideoComponent(session) {
  const videoFormat = session.resolved_video_format || session.video_format_id || session.videoFormat;
  return Boolean(videoFormat && videoFormat !== "-");
}

function renderDebug(app, session, recovery) {
  $("appState").textContent = app.state || "-";
  $("recoveryStatus").textContent = formatRecovery(recovery);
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
  $("model").textContent = formatModel(session, app);
  $("warmup").textContent = formatMs(app.warmupLatencyMs || session.warmup_latency_ms);
  $("lyricsStatus").textContent = formatLyricsStatus(session);
  $("lyricsLatency").textContent = formatMs(session.lyrics_lookup_latency_ms);
  $("streamUrl").textContent = session.stream_url || "-";
  $("statusUrl").textContent = session.statusUrl || "-";
  $("error").textContent = session.error || app.error || "-";
}

function setState(state, active) {
  const sessionState = $("sessionState");
  sessionState.textContent = active ? state : "Idle";
  sessionState.className = "value";
  if (state === "error") sessionState.classList.add("error-text");
}

function formatMs(value) {
  return Number.isFinite(value) && value > 0 ? `${value.toFixed(1)} ms` : "-";
}

function formatSeconds(value) {
  return Number.isFinite(value) && value > 0 ? `${value.toFixed(1)} s` : "-";
}

function formatRecovery(recovery) {
  const state = recovery && recovery.state || "idle";
  if (state === "idle") return "Idle";
  const attempt = Number(recovery.attempt || 0);
  const maximum = Number(recovery.maxAttempts || 0);
  const retryIn = recovery.retryInSeconds;
  if (state === "retry_waiting" && Number.isFinite(retryIn)) {
    return `Retry ${attempt}/${maximum} in ${retryIn.toFixed(1)} s`;
  }
  return `${state.replaceAll("_", " ")} ${attempt}/${maximum}`.trim();
}

function setNowPlayingTitle(title) {
  const nextTitle = String(title || "");
  if (nowTitleText.textContent === nextTitle) return;
  nowTitleText.textContent = nextTitle;
  scheduleTitleMarquee();
}

function scheduleTitleMarquee() {
  if (titleMarqueeFrame) window.cancelAnimationFrame(titleMarqueeFrame);
  titleMarqueeFrame = window.requestAnimationFrame(() => {
    titleMarqueeFrame = null;
    updateTitleMarquee();
  });
}

function updateTitleMarquee() {
  if (titleMarqueeAnimation) titleMarqueeAnimation.cancel();
  titleMarqueeAnimation = null;
  nowTitleText.style.transform = "translateX(0)";
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const overflow = Math.ceil(nowTitleText.scrollWidth - nowTitleText.parentElement.clientWidth);
  if (overflow <= 1) return;
  const travelMs = overflow / TITLE_MARQUEE_PIXELS_PER_SECOND * 1000;
  const totalMs = TITLE_MARQUEE_HOLD_MS * 2 + travelMs * 2;
  titleMarqueeAnimation = nowTitleText.animate([
    {transform: "translateX(0)", offset: 0},
    {transform: "translateX(0)", offset: TITLE_MARQUEE_HOLD_MS / totalMs},
    {transform: `translateX(-${overflow}px)`, offset: (TITLE_MARQUEE_HOLD_MS + travelMs) / totalMs},
    {transform: `translateX(-${overflow}px)`, offset: (TITLE_MARQUEE_HOLD_MS * 2 + travelMs) / totalMs},
    {transform: "translateX(0)", offset: 1}
  ], {
    duration: totalMs,
    iterations: Infinity,
    easing: "linear"
  });
}

function markMediaReady() {
  if (!currentPlayerUrl) return;
  mediaReadyUrl = currentPlayerUrl;
  refreshPlaybackCover();
}

function armPlaybackStartupWatchdog(streamUrl) {
  cancelPlaybackStartupWatchdog();
  if (
    !streamUrl
    || browserPlayer.paused
    || mediaReadyUrl !== streamUrl
    || browserPlayer.readyState < HTMLMediaElement.HAVE_CURRENT_DATA
    || playbackProgressObservedUrl === streamUrl
  ) return;
  playbackStartupUrl = streamUrl;
  playbackStartupBaseline = Number.isFinite(browserPlayer.currentTime) ? browserPlayer.currentTime : 0;
  playbackStartupTimer = window.setTimeout(checkPlaybackStartup, PLAYBACK_START_TIMEOUT_MS);
}

function observePlaybackProgress() {
  if (!playbackStartupUrl || currentPlayerUrl !== playbackStartupUrl) return;
  const currentTime = Number.isFinite(browserPlayer.currentTime) ? browserPlayer.currentTime : 0;
  if (currentTime - playbackStartupBaseline < PLAYBACK_START_PROGRESS_SECONDS) return;
  playbackProgressObservedUrl = playbackStartupUrl;
  cancelPlaybackStartupWatchdog();
}

function cancelPlaybackStartupWatchdog() {
  if (playbackStartupTimer) window.clearTimeout(playbackStartupTimer);
  playbackStartupTimer = null;
  playbackStartupUrl = "";
}

async function checkPlaybackStartup() {
  playbackStartupTimer = null;
  const streamUrl = playbackStartupUrl;
  const currentTime = Number.isFinite(browserPlayer.currentTime) ? browserPlayer.currentTime : 0;
  const progressed = currentTime - playbackStartupBaseline >= PLAYBACK_START_PROGRESS_SECONDS;
  if (!streamUrl || streamUrl !== currentPlayerUrl || browserPlayer.paused || browserPlayer.ended || progressed) {
    if (progressed) playbackProgressObservedUrl = streamUrl;
    cancelPlaybackStartupWatchdog();
    return;
  }
  if (mediaReadyUrl !== streamUrl || browserPlayer.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
    setPlayerStatus("Playback is still waiting for media data.");
    cancelPlaybackStartupWatchdog();
    return;
  }
  if (backendRecoveryActive) {
    setPlayerStatus("The media pipeline is restarting.");
    cancelPlaybackStartupWatchdog();
    return;
  }
  if (activeCurrentItemId === null || autoRetryAttemptedItemId === activeCurrentItemId) {
    setPlayerStatus("Playback remained stationary after its automatic retry.");
    cancelPlaybackStartupWatchdog();
    return;
  }
  autoRetryAttemptedItemId = activeCurrentItemId;
  setPlayerStatus("Playback did not advance; reloading the current track once.");
  cancelPlaybackStartupWatchdog();
  await reloadCurrentTrack(true);
}

async function reloadCurrentTrack(automatic) {
  if (reloadInFlight || activeCurrentItemId === null) return;
  reloadInFlight = true;
  reloadBtn.disabled = true;
  if (!automatic) autoRetryAttemptedItemId = null;
  cancelPlaybackStartupWatchdog();
  detachBrowserPlayer();
  refreshPlaybackCover();
  try {
    await postJson("/api/session/reload", {});
  } catch (error) {
    $("error").textContent = String(error);
    setPlayerStatus(`Current track reload failed: ${error}`);
  } finally {
    reloadInFlight = false;
    await refreshStatus();
  }
}

function renderYtDlpStatus(component) {
  const busy = component.state === "checking" || component.state === "downloading";
  if (component.channel && ytDlpChannel.value !== component.channel) ytDlpChannel.value = component.channel;
  ytDlpChannel.disabled = busy;
  ytDlpUpdateBtn.disabled = busy;
  const active = component.activeVersion || "bundled";
  const channel = component.activeChannel || component.channel || "nightly";
  ytDlpUpdateBtn.title = `Active: ${active} (${channel}); state: ${component.state || "idle"}`;
}

function renderVocalRemovalStatus(status) {
  const configured = status.vocalRemovalModel || "strong";
  if (vocalRemovalModel.value !== configured) vocalRemovalModel.value = configured;
  const activeName = status.activeModelName || status.modelName || "unknown";
  const configuredName = status.configuredModelName || "unknown";
  vocalRemovalModel.title = `Configured: ${configuredName}; active: ${activeName}`;
  if (status.restartRequired) {
    const label = configured === "strong" ? "Strong" : "Standard";
    configRestartNotice.textContent = `Vocal removal was changed to ${label}. The configuration has been saved. Fully restart Kapp before the new model will be used.`;
    configRestartNotice.hidden = false;
  } else {
    configRestartNotice.hidden = true;
    configRestartNotice.textContent = "";
  }
}

function watchForFirstVideoFrame(streamUrl) {
  cancelVideoFrameWatch();
  if (typeof browserPlayer.requestVideoFrameCallback !== "function") {
    browserPlayer.addEventListener("loadeddata", () => markFirstVideoFrame(streamUrl), {once: true});
    return;
  }
  videoFrameCallbackId = browserPlayer.requestVideoFrameCallback(() => {
    videoFrameCallbackId = null;
    markFirstVideoFrame(streamUrl);
  });
}

function markFirstVideoFrame(streamUrl) {
  if (!streamUrl || currentPlayerUrl !== streamUrl) return;
  firstVideoFrameUrl = streamUrl;
  refreshPlaybackCover();
}

function cancelVideoFrameWatch() {
  if (videoFrameCallbackId === null) return;
  if (typeof browserPlayer.cancelVideoFrameCallback === "function") {
    browserPlayer.cancelVideoFrameCallback(videoFrameCallbackId);
  }
  videoFrameCallbackId = null;
}

function refreshPlaybackCover() {
  if (!playbackCoverContext) return;
  const {current, session, active} = playbackCoverContext;
  renderPlaybackArtwork(current, session, active);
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

function formatModel(session, app) {
  const model = session.model_name || app.modelName || "-";
  const providers = Array.isArray(session.providers) && session.providers.length
    ? session.providers
    : (Array.isArray(app.providers) ? app.providers : []);
  const available = Array.isArray(app.availableProviders) ? app.availableProviders : [];
  const activeText = providers.length ? `\nActive: ${providers.join(", ")}` : "";
  const availableText = available.length ? `\nAvailable: ${available.join(", ")}` : "";
  const fallbackText = app.providerFallbackError ? `\nCoreML fallback: ${app.providerFallbackError}` : "";
  return `${model}${activeText}${availableText}${fallbackText}`;
}

function syncPreferenceControls(preferences) {
  syncingPreferences = true;
  audioMode.value = preferences.audioMode || "cleaned";
  vlcFullscreen.checked = preferences.vlcFullscreen !== false;
  setRandomPlayback(preferences.randomPlayback === true);
  setLyricsEnabled(preferences.lyricsEnabled !== false);
  renderAudioButtons(audioMode.value);
  syncingPreferences = false;
}

function isRandomPlaybackEnabled() {
  return randomToggle.getAttribute("aria-pressed") === "true";
}

function setRandomPlayback(enabled) {
  randomToggle.setAttribute("aria-pressed", enabled ? "true" : "false");
}

function isLyricsEnabled() {
  return lyricsToggle.getAttribute("aria-pressed") === "true";
}

function setLyricsEnabled(enabled) {
  lyricsToggle.setAttribute("aria-pressed", enabled ? "true" : "false");
  if (!enabled) hideLyricsOverlay();
}

function renderAudioButtons(mode) {
  originalVocalToggle.setAttribute("aria-pressed", mode === "original" ? "true" : "false");
}

function renderPauseButton() {
  const paused = browserPlayer.paused;
  pauseGlyph.textContent = paused ? "\u25B6" : "\u23F8";
  pauseBtn.title = paused ? "Resume playback" : "Pause playback";
  pauseBtn.setAttribute("aria-label", paused ? "Resume playback" : "Pause playback");
}

function syncBrowserPlayer(active, streamUrl, state) {
  if (!active || !streamUrl || state === "error") {
    if (currentPlayerUrl) detachBrowserPlayer();
    if (backendRecoveryActive) setPlayerStatus("The media pipeline is restarting.");
    else setPlayerStatus(state === "error" ? "Browser player stopped because the stream errored." : "Browser player idle.");
    return;
  }
  if (streamUrl !== currentPlayerUrl) attachBrowserPlayer(streamUrl, false);
}

function maybeCompleteFinishedPlayback(active, streamUrl, state, session) {
  if (
    !active
    || state !== "finished"
    || !session.stream_drained
    || !streamUrl
    || playbackCompletionUrl === streamUrl
  ) return;
  const currentTime = Number.isFinite(browserPlayer.currentTime) ? browserPlayer.currentTime : 0;
  const finalBufferedEnd = bufferedEndSeconds();
  if (browserPlayer.ended || (finalBufferedEnd > 0 && currentTime >= finalBufferedEnd - 0.1)) {
    acknowledgePlaybackComplete(streamUrl);
  }
}

async function acknowledgePlaybackComplete(streamUrl) {
  if (!streamUrl || playbackCompletionUrl === streamUrl) return;
  playbackCompletionUrl = streamUrl;
  try {
    const completion = await postJson("/api/session/complete", {});
    if (completion.completionAccepted === false) {
      playbackCompletionUrl = "";
      return;
    }
    await refreshStatus();
  } catch (error) {
    playbackCompletionUrl = "";
    $("error").textContent = String(error);
  }
}

function attachBrowserPlayer(streamUrl, force) {
  if (!force && currentPlayerUrl === streamUrl && tsPlayer) return;
  const replacingInterruptedPlayback = (
    backendRecoveryAttempt > 0
    && streamUrl !== currentPlayerUrl
    && (
      pipelineRecoveryToastPending
      || (
        currentPlayerUrl
        && Number.isFinite(browserPlayer.currentTime)
        && browserPlayer.currentTime >= PLAYBACK_START_PROGRESS_SECONDS
      )
    )
  );
  if (streamUrl !== currentPlayerUrl) autoRetryAttemptedItemId = null;
  detachBrowserPlayer();
  currentPlayerUrl = streamUrl;
  mediaReadyUrl = "";
  firstVideoFrameUrl = "";
  playbackProgressObservedUrl = "";
  if (!window.mpegts || !mpegts.isSupported()) {
    setPlayerStatus("mpegts.js is not available in this browser.");
    return;
  }
  tsPlayer = mpegts.createPlayer({
    type: "mpegts",
    isLive: true,
    url: streamUrl
  }, {
    headers: {"X-Kapp-Token": runtimeConfig.token},
    enableWorker: false,
    enableStashBuffer: false,
    audioTrack: trackIndexForMode(audioMode.value),
    audioForwardBufferSeconds: Number(runtimeConfig.frontendBufferSeconds) || 1.0,
    lazyLoad: false
  });
  tsPlayer.on(mpegts.Events.ERROR, (type, detail) => {
    setPlayerStatus(`Browser player error: ${type} ${detail || ""}`.trim());
  });
  tsPlayer.on(mpegts.Events.MEDIA_INFO, () => {
    const tracks = getMpegTsAudioTracks();
    if (tracks && tracks.length >= 2) selectBrowserAudioTrack(audioMode.value, false);
    else scheduleAudioTrackSelection(audioMode.value, false, 6);
  });
  tsPlayer.attachMediaElement(browserPlayer);
  tsPlayer.load();
  watchForFirstVideoFrame(streamUrl);
  setPlayerStatus(`Browser player connected: ${streamUrl}`);
  scheduleAudioTrackSelection(audioMode.value, false, 12);
  scheduleBufferedAutoplay(streamUrl);
  if (replacingInterruptedPlayback) {
    pipelineRecoveryToastPending = false;
    pipelineRecoveryToastShown = false;
    showPlayerRecoveryToast();
  }
}

function selectBrowserAudioTrack(mode, showUnavailable) {
  const tracks = getMpegTsAudioTracks();
  if (!tracks || typeof tracks.length !== "number" || tracks.length < 2) {
    if (showUnavailable) scheduleAudioTrackSelection(mode, true, 12);
    return false;
  }
  clearAudioTrackRetry();
  const switched = typeof tsPlayer.setAudioTrack === "function" ? tsPlayer.setAudioTrack(trackIndexForMode(mode)) : false;
  if (!switched) {
    if (showUnavailable) setPlayerStatus("The MPEG-TS player could not switch audio tracks yet.");
    return false;
  }
  setPlayerStatus(`Playback audio switched to ${mode === "original" ? "original vocals" : "cleaned / no vocals"}.`);
  return true;
}

function getMpegTsAudioTracks() {
  if (!tsPlayer) return null;
  const directTracks = tsPlayer.audioTracks;
  if (directTracks && typeof directTracks.length === "number" && directTracks.length > 0) return directTracks;
  return tsPlayer.mediaInfo && tsPlayer.mediaInfo.audioTracks || directTracks;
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
  if (showUnavailable) setPlayerStatus("Waiting for MPEG-TS audio tracks to be discovered...");
  audioTrackRetryTimer = window.setTimeout(() => {
    audioTrackRetryTimer = null;
    if (!selectBrowserAudioTrack(mode, false)) scheduleAudioTrackSelection(mode, showUnavailable, attemptsRemaining - 1);
  }, 250);
}

function clearAudioTrackRetry() {
  if (audioTrackRetryTimer) {
    window.clearTimeout(audioTrackRetryTimer);
    audioTrackRetryTimer = null;
  }
}

function scheduleBufferedAutoplay(streamUrl) {
  clearBufferedAutoplay();
  const minBufferSeconds = 3.0;
  const maxWaitMs = 9000;
  const startedAt = performance.now();

  const tryPlay = () => {
    if (!tsPlayer || currentPlayerUrl !== streamUrl) return;
    const bufferedAhead = bufferedSecondsAhead();
    if (bufferedAhead >= minBufferSeconds || performance.now() - startedAt >= maxWaitMs) {
      clearBufferedAutoplay();
      browserPlayer.play().catch(() => setPlayerStatus("Browser player is ready. Press play in the video controls."));
      return;
    }
    setPlayerStatus(`Buffering playback (${bufferedAhead.toFixed(1)}s)...`);
  };

  bufferedAutoplayTimer = window.setInterval(tryPlay, 250);
  tryPlay();
}

function clearBufferedAutoplay() {
  if (!bufferedAutoplayTimer) return;
  window.clearInterval(bufferedAutoplayTimer);
  bufferedAutoplayTimer = null;
}

function bufferedSecondsAhead() {
  const currentTime = Number.isFinite(browserPlayer.currentTime) ? browserPlayer.currentTime : 0;
  const ranges = browserPlayer.buffered;
  for (let index = 0; index < ranges.length; index += 1) {
    if (ranges.start(index) <= currentTime && ranges.end(index) >= currentTime) {
      return Math.max(0, ranges.end(index) - currentTime);
    }
  }
  return 0;
}

function bufferedEndSeconds() {
  const ranges = browserPlayer.buffered;
  return ranges.length ? ranges.end(ranges.length - 1) : 0;
}

function trackIndexForMode(mode) {
  return mode === "original" ? 1 : 0;
}

function detachBrowserPlayer() {
  clearAudioTrackRetry();
  clearBufferedAutoplay();
  cancelVideoFrameWatch();
  cancelPlaybackStartupWatchdog();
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
  mediaReadyUrl = "";
  firstVideoFrameUrl = "";
  playbackProgressObservedUrl = "";
  playbackCompletionUrl = "";
  browserPlayer.removeAttribute("src");
  browserPlayer.load();
  renderPauseButton();
  resetLyrics();
}

function setPlayerStatus(message) {
  $("playerStatus").textContent = message;
}

function renderQueue(queue) {
  $("queueList").innerHTML = "";
  for (const item of queue) {
    const li = document.createElement("li");
    li.className = "queue-item";
    const title = item.title || item.url || `Queued item #${item.id}`;
    const performer = item.performer || item.url || "";
    li.innerHTML = `<div class="queue-title">${escapeHtml(title)}</div><div class="queue-meta">#${item.id}${performer ? " - " + escapeHtml(performer) : ""}</div>`;
    const removeButton = document.createElement("button");
    removeButton.className = "queue-remove";
    removeButton.type = "button";
    removeButton.textContent = "\u00d7";
    removeButton.title = `Remove ${title} from queue`;
    removeButton.setAttribute("aria-label", removeButton.title);
    removeButton.addEventListener("click", async () => {
      removeButton.disabled = true;
      try {
        await queueControlCommand("queue.remove", {id: item.id});
        showPlaylistToast("info", "Track removed from queue.");
      } catch (error) {
        $("error").textContent = String(error);
        showPlaylistToast("error", error instanceof Error ? error.message : String(error));
      }
      await refreshStatus();
    });
    li.appendChild(removeButton);
    $("queueList").appendChild(li);
  }
  if (queue.length === 0) {
    const li = document.createElement("li");
    li.className = "queue-empty";
    li.textContent = "No pending songs.";
    $("queueList").appendChild(li);
  }
}

function syncLyrics(current, session, active, preferences) {
  const enabled = preferences.lyricsEnabled !== false;
  setLyricsEnabled(enabled);
  if (!enabled || !active || session.state === "error" || session.state === "finished") {
    hideLyricsOverlay();
    return;
  }
  const summary = session.lyrics || current && current.lyrics || {};
  const hasSynced = summary.hasSyncedLyrics || summary.has_synced_lyrics || Boolean(summary.syncedLyrics);
  const lyricsKey = [
    current && current.id,
    session.source_title || current && current.title,
    session.source_performer || current && current.performer,
    session.lyrics_status || summary.status || "idle"
  ].join("|");
  if (!hasSynced) {
    if (lyricsKey !== currentLyricsKey) resetLyrics();
    currentLyricsKey = lyricsKey;
    hideLyricsOverlay();
    return;
  }
  if (lyricsKey !== currentLyricsKey) {
    currentLyricsKey = lyricsKey;
    parsedLyrics = [];
    activeLyricIndex = -1;
    fetchCurrentLyrics(lyricsKey);
  }
  updateLyricsOverlay();
}

async function fetchCurrentLyrics(expectedKey) {
  if (lyricsFetchInFlight) return;
  lyricsFetchInFlight = true;
  try {
    const response = await fetch(apiUrl("/api/lyrics/current"), {cache: "no-store", headers: apiHeaders()});
    const data = await response.json();
    if (expectedKey !== currentLyricsKey) return;
    const lrc = data.synced_lyrics || data.syncedLyrics || "";
    parsedLyrics = parseLrc(lrc);
    activeLyricIndex = -1;
    if (parsedLyrics.length) startLyricsAnimation();
    else hideLyricsOverlay();
  } catch (error) {
    $("error").textContent = String(error);
    hideLyricsOverlay();
  } finally {
    lyricsFetchInFlight = false;
  }
}

function parseLrc(lrc) {
  const entries = [];
  for (const line of String(lrc || "").split(/\r?\n/)) {
    const matches = [...line.matchAll(/\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]/g)];
    if (!matches.length) continue;
    const text = line.replace(/\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]/g, "").trim();
    if (!text) continue;
    for (const match of matches) {
      const minutes = Number(match[1]);
      const seconds = Number(match[2]);
      const fraction = match[3] ? Number(match[3].padEnd(3, "0").slice(0, 3)) / 1000 : 0;
      entries.push({time: minutes * 60 + seconds + fraction, text});
    }
  }
  return entries.sort((left, right) => left.time - right.time);
}

function startLyricsAnimation() {
  if (lyricsAnimationFrame) return;
  const tick = () => {
    updateLyricsOverlay();
    lyricsAnimationFrame = window.requestAnimationFrame(tick);
  };
  lyricsAnimationFrame = window.requestAnimationFrame(tick);
}

function stopLyricsAnimation() {
  if (!lyricsAnimationFrame) return;
  window.cancelAnimationFrame(lyricsAnimationFrame);
  lyricsAnimationFrame = null;
}

function updateLyricsOverlay() {
  if (!isLyricsEnabled() || !parsedLyrics.length) {
    hideLyricsOverlay();
    return;
  }
  const time = Number.isFinite(browserPlayer.currentTime) ? browserPlayer.currentTime : 0;
  let index = -1;
  for (let i = 0; i < parsedLyrics.length; i += 1) {
    if (parsedLyrics[i].time <= time + 0.12) index = i;
    else break;
  }
  if (index < 0) {
    lyricsOverlay.classList.add("hidden");
    return;
  }
  lyricsOverlay.classList.remove("hidden");
  if (index !== activeLyricIndex) {
    activeLyricIndex = index;
    lyricsCurrent.textContent = parsedLyrics[index].text;
    lyricsNext.textContent = parsedLyrics[index + 1] ? parsedLyrics[index + 1].text : "";
  }
}

function hideLyricsOverlay() {
  lyricsOverlay.classList.add("hidden");
}

function resetLyrics() {
  stopLyricsAnimation();
  currentLyricsKey = "";
  parsedLyrics = [];
  activeLyricIndex = -1;
  hideLyricsOverlay();
}

function formatLyricsStatus(session) {
  const status = session.lyrics_status || session.lyrics && session.lyrics.status || "-";
  const hasSynced = session.lyrics && (session.lyrics.hasSyncedLyrics || session.lyrics.has_synced_lyrics);
  return hasSynced ? `${status} (synced)` : status;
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

function escapeCssUrl(value) {
  return String(value).replace(/["\\\n\r]/g, (char) => `\\${char}`);
}

function apiUrl(path) {
  return new URL(path, runtimeConfig.apiBaseUrl + "/").toString();
}

function apiHeaders(extra = {}) {
  return {...extra, "X-Kapp-Token": runtimeConfig.token};
}

async function bootstrap() {
  if (!window.kapp) throw new Error("Kapp runtime bridge is unavailable.");
  runtimeConfig = await window.kapp.getRuntime();
  initializeAppearance();
  initializeSidebar();
  renderPauseButton();
  await refreshStatus();
  window.setInterval(refreshStatus, 1000);
  window.setInterval(publishMobileClock, 500);
}

bootstrap().catch((error) => {
  loadingTitle.textContent = "Kapp could not start";
  loadingMessage.textContent = error.message || String(error);
});

function updateAppScale() {
  const scale = Math.min(window.innerHeight / 772, window.innerWidth / 320);
  document.documentElement.style.setProperty("--app-scale", String(scale));
}

window.addEventListener("resize", updateAppScale);
window.addEventListener("resize", scheduleTitleMarquee);
updateAppScale();
if (document.fonts && document.fonts.ready) document.fonts.ready.then(scheduleTitleMarquee);
