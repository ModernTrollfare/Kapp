const {spawn} = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const fsp = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const PROVISIONER_REVISION = "micromamba-2.8.1-macos-v3";

function platformKey() {
  return process.platform + "-" + process.arch;
}

function runtimeRootFor(app, platform = process.platform, env = process.env) {
  if (env.KAPP_RUNTIME_ROOT) return path.resolve(env.KAPP_RUNTIME_ROOT);
  if (platform === "win32" && env.LOCALAPPDATA) {
    return path.join(env.LOCALAPPDATA, "Kapp", "runtime");
  }
  // Native extension builds can misparse compiler include flags when the conda
  // prefix contains macOS's "Application Support" path component.
  if (platform === "darwin") return path.join(app.getPath("cache"), "Kapp", "runtime");
  return path.join(app.getPath("userData"), "runtime");
}

async function provisionRuntime(options) {
  const {
    app,
    fetchImpl,
    manifestPath,
    locksDirectory,
    log = () => {},
    onProcess = () => {},
    onStage = () => {}
  } = options;
  const manifest = JSON.parse(await fsp.readFile(manifestPath, "utf8"));
  const target = manifest.platforms[platformKey()];
  if (!target) throw new Error("Kapp has no Python runtime lock for " + platformKey() + ".");

  const condaLockPath = path.join(locksDirectory, target.condaLockFile);
  const pipLockPath = path.join(locksDirectory, target.pipLockFile);
  const condaLockHash = await sha256File(condaLockPath);
  const pipLockHash = await sha256File(pipLockPath);
  const lockHash = crypto.createHash("sha256").update(condaLockHash + ":" + pipLockHash).digest("hex");
  const root = runtimeRootFor(app);
  const mambaRoot = path.join(root, "package-manager");
  const environmentRoot = path.join(root, "envs", target.condaPlatform + "-" + lockHash.slice(0, 16));
  const marker = path.join(environmentRoot, ".kapp-runtime.json");
  const cacheMarker = path.join(mambaRoot, ".kapp-cache-cleaned");
  const runtimeReady = await markerMatches(marker, lockHash);

  onStage(runtimeReady ? "verifying_runtime" : "first_time_setup", runtimeReady ? {
    progress: 90,
    step: "1 of 2",
    message: "Checking the installed runtime"
  } : {
    progress: 4,
    step: "1 of 5",
    message: "Preparing the local runtime"
  });

  const candidates = micromambaCandidates(manifest, target);
  if (!runtimeReady) onStage("preparing_package_manager", {
    progress: 10,
    step: "1 of 5",
    message: "Verifying the package manager"
  });
  const selected = await selectWorkingMicromamba({
    candidates,
    root,
    fetchImpl,
    log,
    onProcess
  });
  const micromamba = selected.path;
  if (runtimeReady) {
    await cleanPackageCacheIfNeeded(micromamba, mambaRoot, cacheMarker, log, onProcess);
    onStage("validating_runtime", {
      progress: 96,
      step: "2 of 2",
      message: "Validating audio and ML components"
    });
    await smokeRuntime(environmentRoot, log, onProcess);
    return runtimeResult(root, environmentRoot, micromamba, selected.version, lockHash, condaLockHash, pipLockHash, target.condaPlatform);
  }

  await fsp.rm(cacheMarker, {force: true});
  log("info", "Installing locked Python runtime " + target.condaPlatform + " " + lockHash.slice(0, 12) + ".");
  onStage("installing_core_runtime", {
    progress: 20,
    step: "2 of 5",
    message: "Downloading and installing the Python runtime"
  });
  const packageCache = await createLockedCondaEnvironment({
    micromamba,
    mambaRoot,
    environmentRoot,
    condaLockPath,
    lockHash,
    log,
    onProcess
  });
  const python = path.join(environmentRoot, process.platform === "win32" ? "python.exe" : "bin/python");
  log("info", "Installing hash-pinned Python wheels.");
  onStage("installing_ml_components", {
    progress: 72,
    step: "3 of 5",
    message: "Installing audio and ML components"
  });
  await runCommand(python, [
    "-m", "pip", "install", "--no-deps", "--require-hashes", "--no-cache-dir",
    "--disable-pip-version-check", "--requirement", pipLockPath
  ], {log, onProcess});
  onStage("validating_runtime", {
    progress: 88,
    step: "4 of 5",
    message: "Validating audio and ML components"
  });
  await smokeRuntime(environmentRoot, log, onProcess);
  await fsp.writeFile(marker, JSON.stringify({
    lockSha256: lockHash,
    micromambaVersion: selected.version,
    platform: target.condaPlatform,
    installedAt: new Date().toISOString()
  }, null, 2) + "\n", "utf8");

  onStage("finalizing_runtime", {
    progress: 96,
    step: "5 of 5",
    message: "Cleaning temporary setup files"
  });
  await cleanPackageCacheIfNeeded(micromamba, mambaRoot, cacheMarker, log, onProcess, packageCache);
  onStage("runtime_ready", {
    progress: 100,
    step: "5 of 5",
    message: "Local runtime is ready"
  });
  return runtimeResult(root, environmentRoot, micromamba, selected.version, lockHash, condaLockHash, pipLockHash, target.condaPlatform);
}

function micromambaCandidates(manifest, target) {
  const primary = {
    version: manifest.micromambaVersion,
    binaryName: target.binaryName,
    url: target.url,
    sha256: target.sha256
  };
  return [primary, ...(target.fallbacks || [])];
}

async function selectWorkingMicromamba(options) {
  const {
    candidates,
    root,
    fetchImpl,
    log = () => {},
    onProcess = () => {},
    startIndex = 0,
    commandRunner = runCommand,
    verifier = ensureVerifiedMicromamba
  } = options;
  let lastError;
  for (let index = startIndex; index < candidates.length; index += 1) {
    const candidate = candidates[index];
    const toolsRoot = path.join(root, "tools", "micromamba", candidate.version);
    const destination = path.join(toolsRoot, candidate.binaryName);
    await fsp.mkdir(toolsRoot, {recursive: true});
    await verifier({fetchImpl, target: candidate, destination, log});
    try {
      await commandRunner(destination, ["--version"], {log, onProcess});
      log("info", "Using micromamba " + candidate.version + ".");
      return {index, path: destination, version: candidate.version};
    } catch (error) {
      lastError = error;
      log("warn", "Micromamba " + candidate.version + " failed its startup check: " + error.message);
    }
  }
  throw new Error("No compatible micromamba bootstrap could start on this machine.", {cause: lastError});
}

async function createLockedCondaEnvironment(options) {
  const {
    micromamba,
    mambaRoot,
    environmentRoot,
    condaLockPath,
    lockHash,
    log = () => {},
    onProcess = () => {},
    commandRunner = runCommand,
    packageCacheParent = process.platform === "win32"
      ? path.join(os.homedir(), "Kp")
      : path.join(os.tmpdir(), "Kp")
  } = options;
  let lastError;
  await removeTree(packageCacheParent, log, false);
  await fsp.mkdir(packageCacheParent, {recursive: true});

  await removeTree(path.join(mambaRoot, "pkgs"), log, false);
  for (let attempt = 1; attempt <= 2; attempt += 1) {
    const packageCache = path.join(packageCacheParent, String(attempt));
    if (fs.existsSync(environmentRoot)) {
      log("warn", "Removing an incomplete managed Python runtime.");
      await removeTree(environmentRoot, log, true);
    }
    await removeTree(packageCache, log, false);
    await fsp.mkdir(path.dirname(environmentRoot), {recursive: true});
    await fsp.mkdir(packageCache, {recursive: true});

    try {
      log("info", "Using short-path package cache " + packageCache + ".");
      await commandRunner(micromamba, [
        "create", "--yes", "--no-rc", "--root-prefix", mambaRoot,
        "--prefix", environmentRoot, "--file", condaLockPath
      ], {
        env: managedMambaEnvironment(mambaRoot, packageCache),
        log,
        onProcess
      });
      return packageCache;
    } catch (error) {
      lastError = error;
      await removeTree(environmentRoot, log, true);
      await removeTree(packageCache, log, false);
      if (isNativeCrash(error)) break;
      if (attempt < 2) {
        log("warn", "Runtime package extraction failed; cleared temporary files and retrying once.");
      }
    }
  }
  throw lastError;
}

async function removeTree(target, log, required) {
  try {
    await fsp.rm(target, {recursive: true, force: true, maxRetries: 8, retryDelay: 500});
  } catch (error) {
    if (required) {
      throw new Error("Could not clean incomplete runtime at " + target + ": " + error.message, {cause: error});
    }
    log("warn", "Could not remove temporary runtime files at " + target + ": " + error.message);
  }
}

async function cleanPackageCacheIfNeeded(micromamba, mambaRoot, cacheMarker, log, onProcess, packageCache) {
  if (fs.existsSync(cacheMarker)) return;
  if (packageCache) {
    await removeTree(packageCache, log, false);
    try {
      await fsp.mkdir(path.dirname(cacheMarker), {recursive: true});
      await fsp.writeFile(cacheMarker, new Date().toISOString() + "\n", "utf8");
    } catch (error) {
      log("warn", "Could not record runtime package-cache cleanup: " + error.message);
    }
    return;
  }
  try {
    await runCommand(micromamba, ["--no-rc", "--root-prefix", mambaRoot, "clean", "--all", "--yes"], {
      env: managedMambaEnvironment(mambaRoot),
      log,
      onProcess
    });
    await fsp.mkdir(path.dirname(cacheMarker), {recursive: true});
    await fsp.writeFile(cacheMarker, new Date().toISOString() + "\n", "utf8");
  } catch (error) {
    log("warn", "Runtime package-cache cleanup failed: " + error.message);
  }
}

function managedMambaEnvironment(mambaRoot, packageCache = path.join(mambaRoot, "pkgs")) {
  const environment = {
    ...process.env,
    MAMBA_ROOT_PREFIX: mambaRoot,
    CONDA_PKGS_DIRS: packageCache,
    MAMBA_RETRY_CLEAN_CACHE: "true"
  };
  if (process.platform === "win32") environment.MAMBA_EXTRACT_THREADS = "1";
  return environment;
}

function runtimeResult(root, environmentRoot, micromamba, micromambaVersion, lockHash, condaLockHash, pipLockHash, condaPlatform) {
  const windows = process.platform === "win32";
  return {
    managedRuntimeRoot: root,
    runtimeRoot: environmentRoot,
    backend: path.join(environmentRoot, windows ? "python.exe" : "bin/python"),
    micromamba,
    micromambaVersion,
    lockHash,
    condaLockHash,
    pipLockHash,
    condaPlatform
  };
}

async function ensureVerifiedMicromamba({fetchImpl, target, destination, log}) {
  if (fs.existsSync(destination)) {
    if (await sha256File(destination) === target.sha256.toLowerCase()) return;
    await fsp.rm(destination, {force: true});
  }
  const temporary = destination + ".download";
  await fsp.rm(temporary, {force: true});
  log("info", "Downloading pinned micromamba bootstrap.");
  const response = await fetchImpl(target.url, {redirect: "follow"});
  if (!response.ok || !response.body) {
    throw new Error("Micromamba download failed with HTTP " + response.status + ".");
  }
  const output = await fsp.open(temporary, "wx");
  const hash = crypto.createHash("sha256");
  try {
    for await (const value of response.body) {
      const chunk = Buffer.from(value);
      hash.update(chunk);
      await output.write(chunk);
    }
  } catch (error) {
    await output.close().catch(() => {});
    await fsp.rm(temporary, {force: true});
    throw error;
  }
  await output.close();
  const actual = hash.digest("hex");
  if (actual !== target.sha256.toLowerCase()) {
    await fsp.rm(temporary, {force: true});
    throw new Error("Micromamba checksum verification failed.");
  }
  if (process.platform !== "win32") await fsp.chmod(temporary, 0o755);
  await fsp.rename(temporary, destination);
}

async function markerMatches(markerPath, lockHash) {
  try {
    const marker = JSON.parse(await fsp.readFile(markerPath, "utf8"));
    return marker.lockSha256 === lockHash;
  } catch (_) {
    return false;
  }
}

async function smokeRuntime(environmentRoot, log, onProcess) {
  const python = path.join(environmentRoot, process.platform === "win32" ? "python.exe" : "bin/python");
  if (!fs.existsSync(python)) throw new Error("Managed Python runtime is missing its interpreter.");
  await runCommand(python, [
    "-c",
    "import audio_separator, numpy, onnxruntime, torch; p=onnxruntime.get_available_providers(); assert 'CPUExecutionProvider' in p; "
      + (process.platform === "win32" ? "assert 'DmlExecutionProvider' in p; " : "")
      + (process.platform === "darwin" ? "assert 'CoreMLExecutionProvider' in p; " : "") + "print(p)"
  ], {log, onProcess});
}

function runCommand(command, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      cwd: options.cwd,
      env: options.env || process.env,
      shell: false,
      windowsHide: true,
      detached: process.platform !== "win32",
      stdio: ["ignore", "pipe", "pipe"]
    });
    options.onProcess?.(child);
    let stderr = "";
    child.stdout.on("data", (chunk) => options.log?.("info", "[runtime] " + chunk.toString().trimEnd()));
    child.stderr.on("data", (chunk) => {
      stderr = (stderr + chunk.toString()).slice(-40000);
      options.log?.("info", "[runtime] " + chunk.toString().trimEnd());
    });
    child.once("error", (error) => {
      options.onProcess?.(null);
      reject(error);
    });
    child.once("exit", (code, signal) => {
      options.onProcess?.(null);
      if (code === 0) resolve();
      else {
        const displayCode = formatExitCode(code, signal);
        const error = new Error(path.basename(command) + " exited with " + displayCode + ": " + stderr.trim());
        error.exitCode = code;
        error.signal = signal;
        reject(error);
      }
    });
  });
}

function formatExitCode(code, signal) {
  if (signal) return "signal " + signal;
  if (process.platform === "win32" && Number.isInteger(code) && code > 0x7fffffff) {
    return "code " + code + " (0x" + code.toString(16).toUpperCase() + ")";
  }
  return "code " + code;
}

function isNativeCrash(error) {
  return process.platform === "win32"
    && Number.isInteger(error?.exitCode)
    && error.exitCode > 0x7fffffff;
}

function sha256File(filePath) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    const stream = fs.createReadStream(filePath);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.once("error", reject);
    stream.once("end", () => resolve(hash.digest("hex")));
  });
}

module.exports = {
  PROVISIONER_REVISION,
  createLockedCondaEnvironment,
  isNativeCrash,
  platformKey,
  provisionRuntime,
  runtimeRootFor,
  selectWorkingMicromamba,
  sha256File
};
