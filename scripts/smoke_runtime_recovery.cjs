const assert = require("node:assert/strict");
const fsp = require("node:fs/promises");
const path = require("node:path");
const {createLockedCondaEnvironment, runtimeRootFor} = require("../electron/runtime_provisioner.cjs");

async function main() {
  const macRuntimeRoot = runtimeRootFor({
    getPath: (name) => name === "cache" ? "/Users/test/Library/Caches" : "/Users/test/Library/Application Support/Kapp"
  }, "darwin", {});
  assert.equal(macRuntimeRoot, path.join("/Users/test/Library/Caches", "Kapp", "runtime"));
  assert.equal(/\s/.test(macRuntimeRoot), false);

  const testRoot = path.resolve(__dirname, "..", "packaging", "out");
  await fsp.mkdir(testRoot, {recursive: true});
  const root = await fsp.mkdtemp(path.join(testRoot, "runtime-recovery-test-"));
  const environmentRoot = path.join(root, "env");
  const packageCacheParent = path.join(root, "cache");
  const caches = [];
  let attempts = 0;

  try {
    const packageCache = await createLockedCondaEnvironment({
      micromamba: "micromamba-test.exe",
      mambaRoot: path.join(root, "mamba"),
      environmentRoot,
      condaLockPath: path.join(root, "runtime.lock"),
      lockHash: "0123456789abcdef",
      packageCacheParent,
      commandRunner: async (_command, _args, options) => {
        attempts += 1;
        const cache = options.env.CONDA_PKGS_DIRS;
        caches.push(cache);
        await fsp.mkdir(environmentRoot, {recursive: true});
        await fsp.writeFile(path.join(environmentRoot, "partial.txt"), "partial");
        await fsp.writeFile(path.join(cache, "partial.txt"), "partial");
        if (attempts === 1) throw new Error("simulated extraction failure");
      }
    });

    assert.equal(attempts, 2);
    assert.notEqual(caches[0], caches[1]);
    await assert.rejects(fsp.access(caches[0]));
    assert.equal(packageCache, caches[1]);
    assert.equal(await fsp.readFile(path.join(environmentRoot, "partial.txt"), "utf8"), "partial");
    process.stdout.write("Runtime provisioning recovery smoke passed.\n");
  } finally {
    await fsp.rm(root, {recursive: true, force: true, maxRetries: 3, retryDelay: 100});
  }
}

main().catch((error) => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
