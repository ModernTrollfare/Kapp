const {app, BrowserWindow, dialog, ipcMain, net, protocol, shell} = require("electron");
const {spawn} = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const fsp = require("node:fs/promises");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {PROVISIONER_REVISION, provisionRuntime, runtimeRootFor} = require("./runtime_provisioner.cjs");
const {MobileGateway} = require("./mobile_gateway.cjs");

const APP_NAME = "Kapp";
const APP_VERSION = app.getVersion();
const CONTROL_HOST = "127.0.0.1";
const PROJECT_ROOT = path.resolve(__dirname, "..");
const MAX_LOG_LINES = 2000;
const MAX_REPORTS = 10;
const MAX_REPORT_BYTES = 100 * 1024 * 1024;

protocol.registerSchemesAsPrivileged([
  {scheme: "app", privileges: {standard: true, secure: true, supportFetchAPI: true, stream: true}}
]);

if (!app.requestSingleInstanceLock()) app.quit();
app.setName(APP_NAME);

let backendProcess = null;
let mainWindow = null;
let shuttingDown = false;
let startupPromise = null;
let backendLineBuffer = "";
let runtimeConfig = null;
let userConfigPath = null;
let runtimeSetupProcess = null;
let runtimeSetupStartedAt = null;
let provisionedRuntime = null;
let controlToken = "";
let mobileGateway = null;
const diagnosticLog = [];

for (const stream of [process.stdout, process.stderr]) {
  if (!stream || typeof stream.on !== "function") continue;
  stream.on("error", (error) => {
    if (!error || !["EPIPE", "ERR_STREAM_DESTROYED"].includes(error.code)) throw error;
  });
}

function log(level, message) {
  const entry = {timestamp: new Date().toISOString(), level, message: String(message)};
  diagnosticLog.push(entry);
  if (diagnosticLog.length > MAX_LOG_LINES) diagnosticLog.splice(0, diagnosticLog.length - MAX_LOG_LINES);
  const target = level === "error" ? console.error : level === "warn" ? console.warn : console.log;
  try {
    target("[" + level + "] " + entry.message);
  } catch (error) {
    if (!error || !["EPIPE", "ERR_STREAM_DESTROYED"].includes(error.code)) throw error;
  }
}

function developmentPaths() {
  const windows = process.platform === "win32";
  const condaRoot = process.env.KARAOKE_CONDA_ROOT
    || path.join(os.homedir(), "miniforge3");
  const condaEnv = process.env.KARAOKE_CONDA_ENV || "audio-separator";
  const envRoot = process.env.KARAOKE_ENV_ROOT
    || (!windows && process.env.CONDA_PREFIX)
    || path.join(condaRoot, "envs", condaEnv);
  return {
    root: PROJECT_ROOT,
    frontend: path.join(PROJECT_ROOT, "frontend"),
    mpegts: path.join(PROJECT_ROOT, "vendor", "mpegts", "1.8.0", "mpegts.js"),
    assets: path.join(PROJECT_ROOT, "assets"),
    backend: process.env.KARAOKE_CONDA_EXECUTABLE
      || path.join(condaRoot, windows ? "Scripts/conda.exe" : "bin/conda"),
    backendArgsPrefix: windows
      ? ["run", "--no-capture-output", "-n", condaEnv, "python", "-m", "karaoke_app.control_server"]
      : ["run", "--no-capture-output", "-p", envRoot, "python", "-m", "karaoke_app.control_server"],
    backendSource: PROJECT_ROOT,
    runtimeRoot: envRoot,
    models: path.join(PROJECT_ROOT, "models"),
    ffmpeg: path.join(envRoot, windows ? "Library/bin/ffmpeg.exe" : "bin/ffmpeg"),
    ffprobe: path.join(envRoot, windows ? "Library/bin/ffprobe.exe" : "bin/ffprobe"),
    ytdlp: path.join(envRoot, windows ? "Scripts/yt-dlp.exe" : "bin/yt-dlp"),
    notices: path.join(PROJECT_ROOT, "THIRD-PARTY-NOTICES.txt"),
    defaultConfig: path.join(PROJECT_ROOT, "packaging", "default-config.json"),
    icon: path.join(PROJECT_ROOT, "assets", process.platform === "win32" ? "app-icon.ico" : "app-icon.png")
  };
}

function packagedPaths() {
  const resources = process.resourcesPath;
  const platformDir = process.platform === "win32" ? "win-x64" : "mac-arm64";
  const nativeName = (name) => process.platform === "win32" ? name + ".exe" : name;
  return {
    root: resources,
    frontend: path.join(resources, "frontend"),
    mpegts: path.join(resources, "frontend", "mpegts.js"),
    assets: path.join(resources, "assets"),
    backend: null,
    backendArgsPrefix: ["-m", "karaoke_app.control_server"],
    backendSource: path.join(resources, "backend-app"),
    runtimeRoot: null,
    managedRuntimeRoot: runtimeRootFor(app),
    runtimeManifest: path.join(resources, "runtime-locks", "runtime-bootstrap.json"),
    runtimeLocks: path.join(resources, "runtime-locks"),
    models: path.join(resources, "models"),
    ffmpeg: path.join(resources, "native", platformDir, nativeName("ffmpeg")),
    ffprobe: path.join(resources, "native", platformDir, nativeName("ffprobe")),
    ytdlp: path.join(resources, "components", "yt-dlp", process.platform === "win32" ? "yt-dlp.exe" : "yt-dlp_macos"),
    notices: path.join(resources, "THIRD-PARTY-NOTICES.txt"),
    defaultConfig: path.join(resources, "config", "default-config.json"),
    icon: path.join(resources, "assets", process.platform === "win32" ? "app-icon.ico" : "app-icon.png")
  };
}

function runtimePaths() {
  const paths = app.isPackaged ? packagedPaths() : developmentPaths();
  const required = app.isPackaged
    ? ["backendSource", "runtimeManifest", "runtimeLocks", "models", "ffmpeg", "ffprobe", "ytdlp", "defaultConfig"]
    : ["backend", "backendSource", "models", "ffmpeg", "ffprobe", "ytdlp", "defaultConfig"];
  for (const key of required) {
    if (!fs.existsSync(paths[key])) throw new Error("Required Kapp resource is missing: " + key);
  }
  return paths;
}

function installAppProtocol(paths) {
  const routes = new Map([
    ["/", path.join(paths.frontend, "control.html")],
    ["/control.html", path.join(paths.frontend, "control.html")],
    ["/control.css", path.join(paths.frontend, "control.css")],
    ["/control.js", path.join(paths.frontend, "control.js")],
    ["/mobile.html", path.join(paths.frontend, "mobile.html")],
    ["/mobile.css", path.join(paths.frontend, "mobile.css")],
    ["/mobile.js", path.join(paths.frontend, "mobile.js")],
    ["/mpegts.js", paths.mpegts],
    ["/assets/placeholder-icon.png", path.join(paths.assets, "placeholder-icon.png")],
    ["/assets/placeholder-note.svg", path.join(paths.assets, "placeholder-note.svg")]
  ]);
  protocol.handle("app", (request) => {
    const target = routes.get(new URL(request.url).pathname);
    if (!target || !fs.existsSync(target)) return new Response("Not found", {status: 404});
    return net.fetch(pathToFileURL(target).toString());
  });
}

function createWindow(paths) {
  mainWindow = new BrowserWindow({
    width: 1360,
    height: 772,
    minWidth: 960,
    minHeight: 600,
    backgroundColor: "#000000",
    icon: paths.icon,
    title: APP_NAME,
    show: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      devTools: !app.isPackaged,
      preload: path.join(__dirname, "preload.cjs")
    }
  });
  mainWindow.removeMenu();
  installNavigationGuards(mainWindow);
  void showStartupLoading("Preparing Karaoke", "Starting Up");
  mainWindow.once("ready-to-show", () => mainWindow.show());
  mainWindow.webContents.on("render-process-gone", (_event, details) => {
    log("error", "Renderer exited: " + details.reason);
    if (mobileGateway) mobileGateway.publishUnavailable("renderer_crashed");
    writeAutomaticReport("renderer-crash").catch((error) => log("error", error));
  });
  mainWindow.webContents.on("did-start-navigation", (_event, url, _inPlace, isMainFrame) => {
    if (isMainFrame && mobileGateway && !url.startsWith("app://kapp/")) {
      mobileGateway.publishUnavailable("renderer_reloading");
    }
  });
  mainWindow.on("close", (event) => {
    if (shuttingDown) return;
    event.preventDefault();
    void showStartupLoading("Shutting down Karaoke", "Cleaning Up");
    Promise.all([shutdownBackend(), shutdownMobileGateway()]).finally(() => {
      shuttingDown = true;
      app.quit();
    });
  });
}

function initializeMobileGateway(paths) {
  mobileGateway = new MobileGateway({
    frontendDirectory: paths.frontend,
    assetsDirectory: paths.assets,
    fetchImpl: (...args) => net.fetch(...args),
    log,
    onCommand: (command) => {
      if (!mainWindow || mainWindow.isDestroyed() || !mainWindow.webContents.getURL().startsWith("app://kapp/")) {
        throw new Error("Kapp renderer is unavailable.");
      }
      mainWindow.webContents.send("kapp:mobile-command", command);
    },
    onLyrics: async () => {
      const lyrics = await getJson("/api/lyrics/current");
      return {
        ...lyrics,
        plainLyrics: lyrics.plainLyrics || lyrics.plain_lyrics || null,
        syncedLyrics: lyrics.syncedLyrics || lyrics.synced_lyrics || null
      };
    }
  });
  mobileGateway.onPairingUpdate = (info) => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send("kapp:mobile-pairing-update", info);
  };
}

function privateLanInterfaces() {
  const interfaces = [];
  for (const [name, addresses] of Object.entries(os.networkInterfaces())) {
    for (const entry of addresses || []) {
      if (entry.family !== "IPv4" || entry.internal || !isPrivateIpv4(entry.address)) continue;
      interfaces.push({name, address: entry.address});
    }
  }
  return interfaces.sort((left, right) => left.name.localeCompare(right.name) || left.address.localeCompare(right.address));
}

function isPrivateIpv4(address) {
  const parts = String(address).split(".").map(Number);
  if (parts.length !== 4 || parts.some((part) => !Number.isInteger(part) || part < 0 || part > 255)) return false;
  return parts[0] === 10
    || (parts[0] === 172 && parts[1] >= 16 && parts[1] <= 31)
    || (parts[0] === 192 && parts[1] === 168);
}

async function shutdownMobileGateway() {
  if (!mobileGateway) return;
  await mobileGateway.stop();
}

function installNavigationGuards(window) {
  const contents = window.webContents;
  contents.setWindowOpenHandler(() => ({action: "deny"}));
  contents.on("will-navigate", (event, url) => {
    if (!url.startsWith("app://kapp/") && !url.startsWith("data:text/html")) event.preventDefault();
  });
  contents.on("will-redirect", (event) => event.preventDefault());
  contents.on("before-input-event", (event, input) => {
    const key = String(input.key || "").toLowerCase();
    const modifier = input.control || input.meta;
    const refresh = key === "f5" || (modifier && key === "r");
    const history = (input.alt && (key === "left" || key === "right"))
      || key === "browserback" || key === "browserforward";
    if (refresh || history) event.preventDefault();
  });
}

async function startApplication(paths) {
  if (startupPromise) return startupPromise;
  startupPromise = (async () => {
    await prepareRuntime(paths);
    userConfigPath = await ensureUserConfig(paths);
    await showStartupLoading("Preparing Karaoke", "Starting Up");
    controlToken = crypto.randomBytes(32).toString("base64url");
    runtimeConfig = null;
    const listening = await startBackend(paths, userConfigPath);
    const userConfig = JSON.parse(await fsp.readFile(userConfigPath, "utf8"));
    runtimeConfig = {
      apiBaseUrl: "http://" + CONTROL_HOST + ":" + listening.port,
      token: controlToken,
      version: APP_VERSION,
      packaged: app.isPackaged,
      configPath: userConfigPath,
      frontendBufferSeconds: userConfig.playback.frontendBufferSeconds
    };
    await waitForBackendReady(180000);
    if (mainWindow && !mainWindow.isDestroyed()) await mainWindow.loadURL("app://kapp/");
  })().catch(async (error) => {
    log("error", "Startup failed: " + (error.stack || error));
    await writeAutomaticReport("startup-failure");
    showRecoveryScreen();
    throw error;
  }).finally(() => {
    startupPromise = null;
  });
  return startupPromise;
}

async function ensureUserConfig(paths) {
  const configPath = path.join(app.getPath("userData"), "config.json");
  await fsp.mkdir(path.dirname(configPath), {recursive: true});
  try {
    await fsp.access(configPath, fs.constants.F_OK);
  } catch (error) {
    if (!error || error.code !== "ENOENT") throw error;
    await fsp.copyFile(paths.defaultConfig, configPath, fs.constants.COPYFILE_EXCL);
    log("info", "Created default user configuration: " + configPath);
  }
  log("info", "Using user configuration: " + configPath);
  return configPath;
}

async function prepareRuntime(paths) {
  if (!app.isPackaged) return;
  runtimeSetupStartedAt = null;
  const runtime = await provisionRuntime({
    app,
    fetchImpl: (...args) => net.fetch(...args),
    manifestPath: paths.runtimeManifest,
    locksDirectory: paths.runtimeLocks,
    log,
    onProcess: (child) => { runtimeSetupProcess = child; },
    onStage: (stage, details = {}) => {
      if (stage === "first_time_setup") runtimeSetupStartedAt = Date.now();
      if (runtimeSetupStartedAt) {
        void showStartupLoading("Setting Up Karaoke", details.message || "Preparing the local runtime", {
          progress: details.progress,
          step: details.step,
          startedAt: runtimeSetupStartedAt,
          estimated: true
        }).catch(() => {});
      }
    }
  });
  Object.assign(paths, runtime);
  provisionedRuntime = runtime;
  if (!fs.existsSync(paths.backend)) throw new Error("Managed Python runtime was not provisioned correctly.");
}

function showStartupLoading(title, message, options = {}) {
  return loadTransientPage(loadingPageUrl(title, message, options));
}

async function loadTransientPage(url) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (mainWindow.webContents.getURL() === url) return;
  try {
    await mainWindow.loadURL(url);
  } catch (error) {
    // Loading/progress/recovery pages intentionally replace each other during
    // startup and shutdown. Electron reports the displaced navigation as -3
    // (ERR_ABORTED); it is not an application startup failure.
    if (isNavigationAbort(error)) return;
    throw error;
  }
}

function isNavigationAbort(error) {
  return error?.code === "ERR_ABORTED"
    || error?.errno === -3
    || /\(-3\) loading/.test(String(error?.message || error || ""));
}

function startBackend(paths, configPath) {
  const backendArgs = [
    ...paths.backendArgsPrefix,
    "--host", CONTROL_HOST,
    "--port", "0",
    "--models-dir", paths.models,
    "--ffmpeg", paths.ffmpeg,
    "--ffprobe", paths.ffprobe,
    "--yt-dlp", paths.ytdlp,
    "--user-data-dir", app.getPath("userData"),
    "--config", configPath
  ];
  if (process.platform === "darwin") {
    backendArgs.push(
      "--coreml-cache-dir", path.join(app.getPath("cache"), "Kapp", "coreml")
    );
  }
  if (app.isPackaged) backendArgs.push("--packaged");
  if (process.env.KARAOKE_DISABLE_YTDLP_UPDATES === "1") backendArgs.push("--disable-ytdlp-updates");
  if (process.env.KARAOKE_ADAPTIVE_INFERENCE === "0") backendArgs.push("--no-adaptive-inference");
  if (process.env.KARAOKE_ADAPTIVE_MAX_CONTEXT_SECONDS) {
    backendArgs.push("--adaptive-max-context-seconds", process.env.KARAOKE_ADAPTIVE_MAX_CONTEXT_SECONDS);
  }
  log("info", "Starting backend: " + paths.backend);
  const runtimePathEntries = process.platform === "win32"
    ? [paths.runtimeRoot, path.join(paths.runtimeRoot, "Library", "bin"), path.join(paths.runtimeRoot, "Scripts")]
    : [path.join(paths.runtimeRoot, "bin")];
  const pythonPath = [paths.backendSource, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter);
  backendProcess = spawn(paths.backend, backendArgs, {
    cwd: paths.root,
    shell: false,
    windowsHide: true,
    detached: process.platform !== "win32",
    stdio: ["ignore", "pipe", "pipe"],
    env: {
      ...process.env,
      CONDA_PREFIX: paths.runtimeRoot,
      PATH: [...runtimePathEntries, path.dirname(paths.ffmpeg), process.env.PATH || ""].join(path.delimiter),
      PYTHONPATH: pythonPath,
      KARAOKE_CONTROL_TOKEN: controlToken,
      KARAOKE_YTDLP_ARGS_JSON: process.env.KARAOKE_YTDLP_ARGS_JSON
        || JSON.stringify([])
    }
  });
  backendProcess.stderr.on("data", (chunk) => log("error", "[backend] " + chunk.toString().trimEnd()));
  backendProcess.on("exit", (code, signal) => {
    const unexpected = !shuttingDown && code !== 0;
    log(unexpected ? "error" : "info", "Backend exited: code=" + code + " signal=" + signal);
    if (unexpected) writeAutomaticReport("backend-crash").catch((error) => log("error", error));
  });
  return waitForListeningEvent(backendProcess);
}

function waitForListeningEvent(child) {
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error("Backend did not publish its listening address.")), 30000);
    const onData = (chunk) => {
      backendLineBuffer += chunk.toString();
      const lines = backendLineBuffer.split(/\r?\n/);
      backendLineBuffer = lines.pop() || "";
      for (const line of lines) {
        log("info", "[backend] " + line);
        try {
          const event = JSON.parse(line);
          if (event.event === "listening") {
            clearTimeout(timeout);
            child.stdout.off("data", onData);
            child.stdout.on("data", (data) => log("info", "[backend] " + data.toString().trimEnd()));
            resolve(event);
            return;
          }
        } catch (_) {
          // Non-JSON output is retained in diagnostics.
        }
      }
    };
    child.stdout.on("data", onData);
    child.once("error", (error) => {
      clearTimeout(timeout);
      reject(error);
    });
    child.once("exit", (code) => {
      clearTimeout(timeout);
      reject(new Error("Backend exited during startup with code " + code + "."));
    });
  });
}

async function waitForBackendReady(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let lastError = new Error("Backend is not ready.");
  while (Date.now() < deadline) {
    try {
      const status = await getJson("/api/app/status");
      if (status.ready) return status;
      if (status.state === "error") throw new Error(status.error || "Model warmup failed.");
    } catch (error) {
      lastError = error;
    }
    await delay(500);
  }
  throw lastError;
}

function showRecoveryScreen() {
  void loadTransientPage(recoveryPageUrl()).catch((error) => {
    log("error", "Recovery screen failed: " + (error.stack || error));
  });
}

async function retryStartup() {
  await shutdownBackend();
  shuttingDown = false;
  const paths = runtimePaths();
  await showStartupLoading("Preparing Karaoke", "Starting Up");
  return startApplication(paths);
}

async function shutdownBackend() {
  if (runtimeSetupProcess && runtimeSetupProcess.exitCode === null) {
    await terminateProcessTree(runtimeSetupProcess.pid, "TERM");
    if (!(await waitForExit(runtimeSetupProcess, 3000))) {
      await terminateProcessTree(runtimeSetupProcess.pid, "KILL");
      await waitForExit(runtimeSetupProcess, 2000);
    }
    runtimeSetupProcess = null;
  }
  if (!backendProcess) return;
  try {
    if (runtimeConfig) await postJson("/api/app/shutdown", {});
  } catch (error) {
    log("warn", "Graceful backend shutdown failed: " + error);
  }
  const processToStop = backendProcess;
  if (!(await waitForExit(processToStop, 7000))) {
    await terminateProcessTree(processToStop.pid, "TERM");
    if (!(await waitForExit(processToStop, 3000))) {
      await terminateProcessTree(processToStop.pid, "KILL");
      await waitForExit(processToStop, 2000);
    }
  }
  backendProcess = null;
  runtimeConfig = null;
}

function terminateProcessTree(pid, signal = "TERM") {
  if (!pid) return Promise.resolve();
  return new Promise((resolve) => {
    const command = process.platform === "win32"
      ? spawn("taskkill.exe", ["/PID", String(pid), "/T", "/F"], {windowsHide: true})
      : spawn("kill", ["-" + signal, "-" + pid]);
    command.once("error", () => resolve());
    command.once("exit", () => resolve());
  });
}

function waitForExit(child, timeoutMs) {
  return new Promise((resolve) => {
    if (!child || child.exitCode !== null) return resolve(true);
    const timer = setTimeout(() => resolve(false), timeoutMs);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve(true);
    });
  });
}

function apiRequest(pathname, method, body) {
  if (!runtimeConfig) return Promise.reject(new Error("Backend runtime is unavailable."));
  const payload = body === undefined ? null : Buffer.from(JSON.stringify(body));
  return new Promise((resolve, reject) => {
    const request = http.request({
      hostname: CONTROL_HOST,
      port: new URL(runtimeConfig.apiBaseUrl).port,
      path: pathname,
      method,
      headers: {
        "X-Kapp-Token": controlToken,
        ...(payload ? {"Content-Type": "application/json", "Content-Length": payload.length} : {})
      },
      timeout: 3000
    }, (response) => {
      const chunks = [];
      response.on("data", (chunk) => chunks.push(chunk));
      response.on("end", () => {
        const raw = Buffer.concat(chunks).toString("utf8");
        if (response.statusCode >= 400) return reject(new Error(raw || "HTTP " + response.statusCode));
        try {
          resolve(raw ? JSON.parse(raw) : {});
        } catch (error) {
          reject(error);
        }
      });
    });
    request.on("error", reject);
    request.on("timeout", () => request.destroy(new Error("Request timed out.")));
    request.end(payload || undefined);
  });
}

function getJson(pathname) {
  return apiRequest(pathname, "GET");
}

function postJson(pathname, body) {
  return apiRequest(pathname, "POST", body);
}

async function collectDiagnostics(reason) {
  let backend = null;
  try {
    if (runtimeConfig) backend = await getJson("/api/diagnostics/snapshot");
  } catch (error) {
    backend = {error: String(error)};
  }
  return {
    reason,
    generatedAt: new Date().toISOString(),
    app: {
      name: APP_NAME,
      version: APP_VERSION,
      packaged: app.isPackaged,
      provisionerRevision: PROVISIONER_REVISION
    },
    system: {
      platform: process.platform,
      arch: process.arch,
      versions: process.versions,
      os: {type: os.type(), release: os.release(), version: os.version()},
      cpu: os.cpus()[0]?.model || "unknown",
      logicalCpuCount: os.cpus().length,
      totalMemoryBytes: os.totalmem()
    },
    runtime: runtimeConfig,
    managedRuntime: provisionedRuntime,
    backend,
    logs: [...diagnosticLog]
  };
}

async function exportDiagnostics() {
  const result = await dialog.showSaveDialog(mainWindow, {
    title: "Export Kapp diagnostics",
    defaultPath: "Kapp-diagnostics-" + timestampForFile() + ".json",
    filters: [{name: "JSON", extensions: ["json"]}]
  });
  if (result.canceled || !result.filePath) return {canceled: true};
  await fsp.writeFile(result.filePath, JSON.stringify(await collectDiagnostics("user-export"), null, 2), "utf8");
  return {path: result.filePath};
}

async function writeAutomaticReport(reason) {
  const reportDir = path.join(app.getPath("userData"), "diagnostics");
  await fsp.mkdir(reportDir, {recursive: true});
  const reportPath = path.join(reportDir, "Kapp-" + reason + "-" + timestampForFile() + ".json");
  await fsp.writeFile(reportPath, JSON.stringify(await collectDiagnostics(reason), null, 2), "utf8");
  await pruneReports(reportDir);
  return reportPath;
}

async function pruneReports(reportDir) {
  const entries = (await fsp.readdir(reportDir, {withFileTypes: true}))
    .filter((entry) => entry.isFile() && entry.name.endsWith(".json"));
  const reports = await Promise.all(entries.map(async (entry) => {
    const filePath = path.join(reportDir, entry.name);
    const stat = await fsp.stat(filePath);
    return {filePath, size: stat.size, mtimeMs: stat.mtimeMs};
  }));
  reports.sort((a, b) => b.mtimeMs - a.mtimeMs);
  let total = 0;
  for (let index = 0; index < reports.length; index += 1) {
    total += reports[index].size;
    if (index >= MAX_REPORTS || total > MAX_REPORT_BYTES) await fsp.unlink(reports[index].filePath);
  }
}

function timestampForFile() {
  return new Date().toISOString().replace(/[:.]/g, "-");
}

function loadingPageUrl(title, message, options = {}) {
  return dataPageUrl(title, message, "", options);
}

function recoveryPageUrl() {
  const actions = "<div class=\"actions\"><button onclick=\"window.kapp.retryBackend()\">Retry</button>"
    + "<button onclick=\"window.kapp.exportDiagnostics()\">Export diagnostics</button>"
    + "<button onclick=\"window.kapp.quit()\">Quit</button></div>";
  return dataPageUrl("Kapp could not start", "Please retry or export diagnostics.", actions);
}

function dataPageUrl(title, message, actions, options = {}) {
  const hasProgress = Number.isFinite(options.progress);
  const mainClass = hasProgress ? " class=\"has-progress\"" : "";
  const progress = hasProgress ? Math.max(0, Math.min(100, Math.round(options.progress))) : 0;
  const progressMarkup = hasProgress
    ? "<div class=\"setup-progress\"><div class=\"progress-meta\"><span>" + escapeHtml(options.step || "Setup")
      + "</span><span>" + progress + "% estimated</span></div><div class=\"progress-track\"><div class=\"progress-fill\" style=\"width:"
      + progress + "%\"></div></div><p class=\"elapsed\" id=\"elapsed\">Setup is active</p></div>"
    : "";
  const timerScript = hasProgress && Number.isFinite(options.startedAt)
    ? "<script>(()=>{const started=" + Math.floor(options.startedAt) + ";const node=document.getElementById('elapsed');"
      + "const update=()=>{const seconds=Math.max(0,Math.floor((Date.now()-started)/1000));const minutes=Math.floor(seconds/60);"
      + "const rest=String(seconds%60).padStart(2,'0');node.textContent='Elapsed '+minutes+':'+rest+' Â· Setup is still active';};"
      + "update();setInterval(update,1000);})();</script>"
    : "";
  const html = "<!doctype html><html><head><meta charset=\"utf-8\"><title>Kapp</title>"
    + "<style>html,body{height:100%;margin:0;background:#0a0d10;color:#f2f2f7;font-family:\"Segoe UI\",system-ui,sans-serif}"
    + "body{display:grid;place-items:center}main{display:flex;align-items:flex-start;gap:18px;width:fit-content;max-width:calc(100vw - 64px)}main.has-progress{width:min(520px,calc(100vw - 64px))}.spinner{flex:0 0 auto;width:34px;height:34px;border:3px solid #2a3a48;border-top-color:#f2f2f7;border-radius:50%;animation:spin 900ms linear infinite}"
    + "section{min-width:0;flex:1}h1{margin:0 0 4px;font-size:24px}p{margin:0;color:#9ba8b5}.setup-progress{margin-top:22px}.progress-meta{display:flex;justify-content:space-between;gap:20px;margin-bottom:8px;color:#c9d2dc;font-size:13px}.progress-track{height:7px;overflow:hidden;border-radius:4px;background:#25313c}.progress-fill{height:100%;border-radius:4px;background:#f2f2f7;transition:width 300ms ease}.elapsed{margin-top:9px;font-size:12px}.actions{display:flex;gap:8px;margin-top:18px}button{padding:8px 14px;border:1px solid #526579;border-radius:6px;background:#111a22;color:#fff}@keyframes spin{to{transform:rotate(360deg)}}</style>"
    + "</head><body><main" + mainClass + "><div class=\"spinner\"></div><section><h1>" + escapeHtml(title) + "</h1><p>"
    + escapeHtml(message) + "</p>" + progressMarkup + actions + "</section></main>" + timerScript + "</body></html>";
  return "data:text/html;charset=utf-8," + encodeURIComponent(html);
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[char]));
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

ipcMain.handle("kapp:get-runtime", () => {
  if (!runtimeConfig) throw new Error("Kapp backend is not ready.");
  return {...runtimeConfig};
});
ipcMain.handle("kapp:export-diagnostics", () => exportDiagnostics().catch((error) => ({error: String(error)})));
ipcMain.handle("kapp:show-config-file", () => {
  if (!userConfigPath) throw new Error("Kapp user configuration is not ready.");
  shell.showItemInFolder(userConfigPath);
  return userConfigPath;
});
ipcMain.handle("kapp:open-notices", () => shell.openPath(runtimePaths().notices));
ipcMain.handle("kapp:retry-backend", () => retryStartup());
ipcMain.handle("kapp:quit", () => app.quit());
ipcMain.handle("kapp:mobile-interfaces", (event) => {
  assertMainRenderer(event);
  return privateLanInterfaces();
});
ipcMain.handle("kapp:mobile-open-pairing", async (event, address) => {
  assertMainRenderer(event);
  if (!mobileGateway) throw new Error("Mobile gateway is unavailable.");
  const allowed = privateLanInterfaces().some((entry) => entry.address === address);
  if (!allowed) throw new Error("Select an active private-network adapter.");
  return mobileGateway.start(address);
});
ipcMain.handle("kapp:mobile-close-pairing", (event) => {
  assertMainRenderer(event);
  if (mobileGateway) mobileGateway.closePairing();
});
ipcMain.handle("kapp:mobile-publish-snapshot", (event, snapshot) => {
  assertMainRenderer(event);
  if (mobileGateway) mobileGateway.publishSnapshot(snapshot);
});
ipcMain.on("kapp:mobile-publish-clock", (event, clock) => {
  assertMainRenderer(event);
  if (mobileGateway) mobileGateway.publishClock(clock);
});
ipcMain.handle("kapp:mobile-command-result", (event, result) => {
  assertMainRenderer(event);
  if (mobileGateway) mobileGateway.resolveCommand(result || {});
});

function assertMainRenderer(event) {
  if (!mainWindow || mainWindow.isDestroyed() || event.sender !== mainWindow.webContents) {
    throw new Error("Untrusted renderer IPC request.");
  }
}

app.on("second-instance", () => {
  if (!mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
});

app.whenReady().then(async () => {
  try {
    const paths = runtimePaths();
    installAppProtocol(paths);
    createWindow(paths);
    initializeMobileGateway(paths);
    await startApplication(paths);
  } catch (_) {
    // Startup failures are recorded and displayed by startApplication.
  }
});

app.on("window-all-closed", () => {
  app.quit();
});

app.on("before-quit", (event) => {
  if (shuttingDown) return;
  event.preventDefault();
  void showStartupLoading("Shutting down Karaoke", "Cleaning Up");
  Promise.all([shutdownBackend(), shutdownMobileGateway()]).finally(() => {
    shuttingDown = true;
    app.quit();
  });
});
