const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(window.location.search);
const demoMode = params.get("demo") === "1";

let currentPage = "current";
let progressTimer = null;
let toastTimer = null;
let playlistToastTimer = null;
let state = emptyState();
let lyricsLookupKey = "";
let lyricsLookupInFlight = false;
let cachedLyricsResult = null;
let eventSource = null;
let lastClockAt = 0;
const pendingCommands = new Map();
const earlyCommandResults = new Map();

const api = demoMode ? createDemoApi() : createHttpApi();

document.querySelectorAll(".tab-button").forEach((button) => {
  button.addEventListener("click", () => showPage(button.dataset.target));
});

$("mobilePause").addEventListener("click", () => runControl(async () => {
  await api.playerCommand(state.player.paused ? "resume" : "pause");
}));
$("mobileSkip").addEventListener("click", () => runControl(() => api.skip()));
$("mobileReload").addEventListener("click", () => runControl(() => api.reload()));
$("mobileOriginalVocal").addEventListener("click", () => updatePreference({audioMode: state.preferences.audioMode === "original" ? "cleaned" : "original"}));
$("mobilePlayerLyrics").addEventListener("click", () => updatePreference({lyricsEnabled: !state.preferences.lyricsEnabled}));
$("mobileRandom").addEventListener("click", () => updatePreference({randomPlayback: !state.preferences.randomPlayback}));
$("mobileClearQueue").addEventListener("click", async () => {
  try {
    await api.clearQueue();
    showPlaylistToast("info", "Queue cleared successfully.");
    await refreshStatus();
  } catch (error) {
    showPlaylistToast("error", errorMessage(error));
  }
});
$("mobileQueueForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = $("mobileUrl").value.trim();
  if (!url) return;
  setQueueResolving(true);
  try {
    await api.addQueue(url);
    $("mobileUrl").value = "";
    await refreshStatus();
  } catch (error) {
    showPlaylistToast("error", `Track not added: ${errorMessage(error)}`);
  } finally {
    setQueueResolving(false);
  }
});
$("mobileQueue").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-remove-id]");
  if (!button) return;
  button.disabled = true;
  try {
    await api.removeQueue(Number(button.dataset.removeId));
    showPlaylistToast("info", "Track removed from queue.");
    await refreshStatus();
  } catch (error) {
    showPlaylistToast("error", errorMessage(error));
  }
});
$("mobilePlaylistToast").addEventListener("click", dismissPlaylistToast);
$("mobileToast").addEventListener("click", dismissGlobalToast);
$("lyricsRetry").addEventListener("click", () => refreshLyrics(true));

function emptyState() {
  return {
    connected: false,
    active: false,
    current: null,
    queue: [],
    player: {paused: true, currentTime: 0, duration: 0, ready: false},
    preferences: {audioMode: "cleaned", lyricsEnabled: true, randomPlayback: false},
    recovery: {state: "idle"}
  };
}

function createHttpApi() {
  const headers = (json = false) => ({...(json ? {"Content-Type": "application/json"} : {}), ...csrfHeader()});
  const request = async (path, options = {}) => {
    const response = await fetch(path, {...options, credentials: "same-origin", cache: "no-store", headers: {...headers(Boolean(options.body)), ...(options.headers || {})}});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `Request failed: ${response.status}`);
    return data;
  };
  const command = async (type, payload = {}, expectedTrackId = null) => {
    const accepted = await request("/mobile/api/commands", {
      method: "POST",
      body: JSON.stringify({type, payload, expectedTrackId})
    });
    return new Promise((resolve, reject) => {
      const timeout = window.setTimeout(() => {
        pendingCommands.delete(accepted.commandId);
        reject(new Error("Kapp did not finish the control request."));
      }, type === "queue.add" ? 90000 : 30000);
      pendingCommands.set(accepted.commandId, {resolve, reject, timeout});
      const early = earlyCommandResults.get(accepted.commandId);
      if (early) {
        earlyCommandResults.delete(accepted.commandId);
        settleCommand(early);
      }
    });
  };
  return {
    claim: (secret) => request("/mobile/api/pair", {method: "POST", body: JSON.stringify({secret}), headers: {"Content-Type": "application/json"}}),
    playerCommand: (value) => command(value === "pause" ? "player.pause" : "player.resume", {}, state.current && state.current.id),
    skip: () => command("player.skip", {}, state.current && state.current.id),
    reload: () => command("player.reload", {}, state.current && state.current.id),
    preferences: async (values) => {
      if (values.audioMode !== undefined) await command("preferences.setAudioMode", {value: values.audioMode});
      if (values.lyricsEnabled !== undefined) await command("preferences.setLyricsEnabled", {value: values.lyricsEnabled});
      if (values.randomPlayback !== undefined) await command("preferences.setRandomPlayback", {value: values.randomPlayback});
    },
    addQueue: (url) => command("queue.add", {url}),
    clearQueue: () => command("queue.clear"),
    removeQueue: (id) => command("queue.remove", {id}),
    lyrics: (refresh) => request(`/mobile/api/lyrics${refresh ? "?refresh=1" : ""}`)
  };
}

function csrfHeader() {
  const cookie = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith("kapp_mobile_csrf="));
  return cookie ? {"X-Kapp-CSRF": cookie.slice(cookie.indexOf("=") + 1)} : {};
}

function createDemoApi() {
  let demo = {
    connected: true,
    active: true,
    current: {id: 1, title: "A Current Song With a Long Display Title", performer: "Kapp Demo Performer", thumbnailUrl: "../assets/placeholder-note.svg"},
    queue: [
      {id: 2, title: "Next song title", performer: "Performer"},
      {id: 3, title: "Another queued song with a long title", performer: "Another performer"}
    ],
    player: {paused: false, currentTime: 86, duration: 252, ready: true},
    preferences: {audioMode: "cleaned", lyricsEnabled: true, randomPlayback: false},
    recovery: {state: "idle"}
  };
  const wait = () => new Promise((resolve) => window.setTimeout(resolve, 180));
  return {
    status: async () => structuredClone(demo),
    playerCommand: async (command) => { demo.player.paused = command === "pause"; return structuredClone(demo); },
    skip: async () => { demo.current = demo.queue.shift() || null; demo.active = Boolean(demo.current); demo.player.currentTime = 0; return structuredClone(demo); },
    reload: async () => { demo.player.currentTime = 0; return structuredClone(demo); },
    preferences: async (values) => { demo.preferences = {...demo.preferences, ...values}; return structuredClone(demo); },
    addQueue: async (url) => { await wait(); demo.queue.push({id: Date.now(), title: "Resolved queued track", performer: new URL(url).hostname}); return structuredClone(demo); },
    clearQueue: async () => { demo.queue = []; return structuredClone(demo); },
    removeQueue: async (id) => { demo.queue = demo.queue.filter((item) => item.id !== id); return structuredClone(demo); },
    lyrics: async () => ({status: "found", source: "authorized_demo", plainLyrics: "Plain lyrics appear here.\n\nThis mobile result is independent of the media caption track.", geniusUrl: "https://genius.com/", trackTitle: demo.current && demo.current.title, performer: demo.current && demo.current.performer})
  };
}

async function bootstrap() {
  showPage(new URLSearchParams(window.location.hash.replace(/^#/, "")).get("page") || "current");
  if (!demoMode) {
    const fragment = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const secret = fragment.get("pair");
    if (secret) {
      await api.claim(secret);
      history.replaceState(null, "", window.location.pathname + window.location.search);
    }
    connectEvents();
  } else {
    await refreshStatus();
    progressTimer = window.setInterval(refreshStatus, 1000);
  }
  progressTimer = progressTimer || window.setInterval(interpolateProgress, 250);
}

async function refreshStatus() {
  if (!demoMode) return;
  try {
    const next = await api.status();
    state = normalizeState(next);
    render();
    const nextLyricsKey = lyricsKey(state.current);
    if (nextLyricsKey !== lyricsLookupKey) {
      lyricsLookupKey = nextLyricsKey;
      cachedLyricsResult = null;
      if (nextLyricsKey) void refreshLyrics(false);
      else renderLyricsState("idle", "Nothing playing", "Lyrics will be searched independently when a track starts.");
    }
  } catch (error) {
    state.connected = false;
    renderConnection();
    if (!demoMode) showGlobalToast("error", errorMessage(error));
  }
}

function connectEvents() {
  if (eventSource) eventSource.close();
  eventSource = new EventSource("/mobile/api/events", {withCredentials: true});
  eventSource.addEventListener("snapshot", (event) => applySnapshot(JSON.parse(event.data)));
  eventSource.addEventListener("clock", (event) => applyClock(JSON.parse(event.data)));
  eventSource.addEventListener("command-result", (event) => settleCommand(JSON.parse(event.data)));
  eventSource.addEventListener("unavailable", () => {
    state.connected = true;
    state.player.ready = false;
    render();
  });
  eventSource.onopen = () => {
    state.connected = true;
    renderConnection();
  };
  eventSource.onerror = () => {
    state.connected = false;
    renderConnection();
  };
}

function applySnapshot(data) {
  const previousLyricsKey = lyricsLookupKey;
  state = normalizeState(data);
  state.connected = true;
  lastClockAt = Date.now();
  render();
  const nextLyricsKey = lyricsKey(state.current);
  if (nextLyricsKey !== previousLyricsKey) {
    lyricsLookupKey = nextLyricsKey;
    cachedLyricsResult = null;
    if (nextLyricsKey) void refreshLyrics(false);
    else renderLyricsState("idle", "Nothing playing", "Lyrics will be searched independently when a track starts.");
  }
}

function applyClock(clock) {
  state.player.currentTime = finiteNumber(clock.currentTime, state.player.currentTime, 0);
  state.player.duration = positiveFiniteNumber(clock.duration, state.player.duration, state.current && state.current.duration, 0);
  state.player.paused = Boolean(clock.paused);
  state.player.ready = Boolean(clock.ready);
  lastClockAt = Date.now();
  renderCurrent();
}

function interpolateProgress() {
  if (!state.connected || state.player.paused || !state.player.ready || !lastClockAt) return;
  const now = Date.now();
  const delta = Math.min(0.5, Math.max(0, (now - lastClockAt) / 1000));
  if (!delta) return;
  state.player.currentTime = Math.min(state.player.duration || Infinity, state.player.currentTime + delta);
  lastClockAt = now;
  renderCurrent();
}

function settleCommand(result) {
  const pending = pendingCommands.get(result.commandId);
  if (!pending) {
    earlyCommandResults.set(result.commandId, result);
    window.setTimeout(() => earlyCommandResults.delete(result.commandId), 5000);
    return;
  }
  pendingCommands.delete(result.commandId);
  window.clearTimeout(pending.timeout);
  if (result.status === "rejected") pending.reject(new Error(result.reason || "Kapp rejected the control request."));
  else pending.resolve(result);
}

function normalizeState(data) {
  const session = data.session || {};
  const player = data.player || {};
  return {
    connected: data.connected !== false,
    active: Boolean(data.active),
    current: data.current || null,
    queue: Array.isArray(data.queue) ? data.queue : [],
    player: {
      paused: player.paused !== false,
      currentTime: finiteNumber(player.currentTime, session.playback_position_seconds, 0),
      duration: positiveFiniteNumber(player.duration, data.current && data.current.duration, session.source_duration_seconds, 0),
      ready: Boolean(player.ready)
    },
    preferences: {
      audioMode: data.preferences && data.preferences.audioMode === "original" ? "original" : "cleaned",
      lyricsEnabled: data.preferences ? data.preferences.lyricsEnabled !== false : true,
      randomPlayback: Boolean(data.preferences && data.preferences.randomPlayback)
    },
    recovery: data.recovery || {state: "idle"}
  };
}

function render() {
  renderConnection();
  renderCurrent();
  renderPlaylist();
}

function renderConnection() {
  const connection = $("connectionState");
  connection.classList.toggle("connected", state.connected);
  connection.classList.toggle("error", !state.connected);
  $("connectionLabel").textContent = state.connected ? "Connected" : "Disconnected";
}

function renderCurrent() {
  const current = state.current;
  const title = current && (current.title || current.sourceTitle) || "No song loaded";
  const performer = current && (current.performer || current.artist || current.uploader) || "Add a URL from Playlist to begin";
  $("mobileTitle").textContent = title;
  $("mobilePerformer").textContent = performer;
  const artwork = $("mobileArtwork");
  const thumbnail = current && (current.thumbnailUrl || current.thumbnail_url);
  artwork.classList.toggle("placeholder", !thumbnail);
  artwork.style.backgroundImage = thumbnail ? `url("${escapeCssUrl(thumbnail)}")` : "";
  artwork.setAttribute("aria-label", `${title} artwork`);

  const elapsed = Math.max(0, state.player.currentTime || 0);
  const duration = Math.max(0, state.player.duration || 0);
  $("mobileElapsed").textContent = formatClock(elapsed);
  $("mobileDuration").textContent = duration ? formatClock(duration) : "-";
  $("mobileProgressFill").style.width = `${duration ? Math.min(100, elapsed / duration * 100) : 0}%`;

  const recoveryActive = ["retry_waiting", "restarting"].includes(state.recovery.state);
  const recoveryExhausted = state.recovery.state === "exhausted";
  $("mobilePause").disabled = !state.active || !state.player.ready || recoveryActive;
  $("mobileSkip").disabled = !state.current && state.queue.length === 0;
  $("mobileReload").disabled = !state.current || recoveryActive;
  $("mobilePauseGlyph").textContent = `${state.player.paused ? "\u25B6" : "\u23F8"}\uFE0E`;
  $("mobilePause").setAttribute("aria-label", state.player.paused ? "Resume playback" : "Pause playback");
  setPressed($("mobileOriginalVocal"), state.preferences.audioMode === "original");
  setPressed($("mobilePlayerLyrics"), state.preferences.lyricsEnabled);

  if (recoveryActive) showGlobalToast("error", "Playback was interrupted. Kapp is retrying.", false);
  else if (recoveryExhausted) showGlobalToast("error", "Playback could not recover. Reload this track to try again.", false);
}

function renderPlaylist() {
  setPressed($("mobileRandom"), state.preferences.randomPlayback);
  const queue = $("mobileQueue");
  queue.replaceChildren();
  if (!state.queue.length) {
    const empty = document.createElement("li");
    empty.className = "queue-empty";
    empty.textContent = "No pending songs.";
    queue.append(empty);
  } else {
    state.queue.forEach((item) => queue.append(createQueueItem(item)));
  }
  $("mobileClearQueue").disabled = state.queue.length === 0;
}

function createQueueItem(item) {
  const li = document.createElement("li");
  li.className = "queue-item";
  const copy = document.createElement("div");
  copy.className = "queue-item-copy";
  const title = document.createElement("div");
  title.className = "queue-item-title";
  title.textContent = item.title || item.url || "Queued track";
  const meta = document.createElement("div");
  meta.className = "queue-item-meta";
  meta.textContent = `#${item.id} - ${item.performer || item.artist || item.uploader || "Unknown performer"}`;
  copy.append(title, meta);
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "queue-remove";
  remove.dataset.removeId = String(item.id);
  remove.setAttribute("aria-label", `Remove ${title.textContent} from queue`);
  remove.textContent = "\u00D7";
  li.append(copy, remove);
  return li;
}

async function refreshLyrics(force = false) {
  if (!state.current || lyricsLookupInFlight) return;
  lyricsLookupInFlight = true;
  if (force) cachedLyricsResult = null;
  renderLyricsState("searching", "Searching lyrics", "Looking for a confident title and performer match.");
  try {
    const result = await api.lyrics(force);
    cachedLyricsResult = result;
    renderLyrics(result);
  } catch (error) {
    renderLyricsState(navigator.onLine ? "error" : "offline", navigator.onLine ? "Lyrics unavailable" : "You are offline", errorMessage(error));
  } finally {
    lyricsLookupInFlight = false;
  }
}

function renderLyrics(result) {
  const current = state.current;
  $("lyricsTrackLabel").textContent = current ? `${current.title || "Current track"} - ${current.performer || current.artist || "Unknown performer"}` : "No active track";
  const text = result && (result.plainLyrics || result.plain_lyrics);
  if (result && result.status === "found" && text) {
    $("mobileLyricsState").hidden = true;
    $("mobileLyricsText").hidden = false;
    $("mobileLyricsText").textContent = text;
  } else {
    $("mobileLyricsText").hidden = true;
    $("mobileLyricsState").hidden = false;
    renderLyricsState(result && result.status || "not_found", "No confident match", "Try Search again or open the Genius search result.");
  }
  const source = result && result.source;
  $("lyricsSourceLabel").textContent = source ? `Source: ${source}` : "No source matched";
  const geniusUrl = result && result.geniusUrl || geniusSearchUrl(current);
  $("geniusLink").hidden = !geniusUrl;
  if (geniusUrl) $("geniusLink").href = geniusUrl;
}

function renderLyricsState(status, title, message) {
  const container = $("mobileLyricsState");
  container.hidden = false;
  container.className = `lyrics-state ${status === "searching" ? "searching" : ""}`;
  $("lyricsStateTitle").textContent = title;
  $("lyricsStateMessage").textContent = message;
}

function showPage(page) {
  if (!["current", "playlist", "lyrics"].includes(page)) page = "current";
  currentPage = page;
  document.querySelectorAll(".tab-page").forEach((section) => {
    const active = section.dataset.page === page;
    section.hidden = !active;
    section.classList.toggle("active", active);
  });
  document.querySelectorAll(".tab-button").forEach((button) => {
    const active = button.dataset.target === page;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  });
  window.scrollTo(0, 0);
  window.requestAnimationFrame(() => window.scrollTo(0, 0));
  if (page === "lyrics") {
    if (cachedLyricsResult) renderLyrics(cachedLyricsResult);
    else if (state.current) void refreshLyrics(false);
  }
}

async function updatePreference(values) {
  const previous = state.preferences;
  state.preferences = {...previous, ...values};
  render();
  try {
    await api.preferences(values);
    await refreshStatus();
  } catch (error) {
    state.preferences = previous;
    render();
    showGlobalToast("error", errorMessage(error));
  }
}

async function runControl(action) {
  try {
    await action();
    await refreshStatus();
  } catch (error) {
    showGlobalToast("error", errorMessage(error));
  }
}

function setQueueResolving(resolving) {
  $("mobileQueueForm").classList.toggle("resolving", resolving);
  $("mobileAdd").disabled = resolving;
  $("mobileUrl").disabled = resolving;
}

function showPlaylistToast(level, message) {
  window.clearTimeout(playlistToastTimer);
  const toast = $("mobilePlaylistToast");
  toast.className = `mobile-toast visible ${level === "error" ? "error" : ""}`;
  toast.setAttribute("aria-hidden", "false");
  $("mobileToastIcon").textContent = level === "error" ? "\u00D7" : "i";
  $("mobileToastMessage").textContent = message;
  playlistToastTimer = window.setTimeout(dismissPlaylistToast, 4000);
}

function dismissPlaylistToast() {
  window.clearTimeout(playlistToastTimer);
  $("mobilePlaylistToast").classList.remove("visible");
  $("mobilePlaylistToast").setAttribute("aria-hidden", "true");
}

function showGlobalToast(level, message, timeout = true) {
  window.clearTimeout(toastTimer);
  const toast = $("mobileToast");
  toast.className = `global-toast visible ${level === "info" ? "info" : ""}`;
  toast.setAttribute("aria-hidden", "false");
  $("globalToastIcon").textContent = level === "error" ? "\u00D7" : "i";
  $("globalToastMessage").textContent = message;
  if (timeout) toastTimer = window.setTimeout(dismissGlobalToast, 4500);
}

function dismissGlobalToast() {
  window.clearTimeout(toastTimer);
  $("mobileToast").classList.remove("visible");
  $("mobileToast").setAttribute("aria-hidden", "true");
}

function setPressed(element, pressed) { element.setAttribute("aria-pressed", String(Boolean(pressed))); }
function errorMessage(error) { return error instanceof Error ? error.message : String(error); }
function finiteNumber(...values) { for (const value of values) { if (value === null || value === undefined || value === "") continue; const number = Number(value); if (Number.isFinite(number)) return number; } return 0; }
function positiveFiniteNumber(...values) { for (const value of values) { if (value === null || value === undefined || value === "") continue; const number = Number(value); if (Number.isFinite(number) && number > 0) return number; } return 0; }
function formatClock(seconds) { const whole = Math.max(0, Math.floor(Number(seconds) || 0)); return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`; }
function escapeCssUrl(value) { return String(value).replace(/["\\\n\r]/g, "\\$&"); }
function lyricsKey(current) { return current ? String(current.id || `${current.title || ""}|${current.performer || current.artist || ""}`) : ""; }
function geniusSearchUrl(current) {
  if (!current) return "";
  const query = [current.title, current.performer || current.artist].filter(Boolean).join(" ");
  return query ? `https://genius.com/search?q=${encodeURIComponent(query)}` : "";
}

window.addEventListener("pagehide", () => {
  if (progressTimer) window.clearInterval(progressTimer);
  if (eventSource) eventSource.close();
});
bootstrap().catch((error) => {
  state.connected = false;
  renderConnection();
  showGlobalToast("error", errorMessage(error), false);
});
