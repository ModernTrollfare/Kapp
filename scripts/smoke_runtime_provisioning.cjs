const path = require("node:path");
const {provisionRuntime} = require("../electron/runtime_provisioner.cjs");

async function main() {
  const projectRoot = path.resolve(__dirname, "..");
  const runtimeRoot = path.resolve(process.argv[2] || path.join(projectRoot, "packaging", "out", "runtime-smoke"));
  process.env.KAPP_RUNTIME_ROOT = runtimeRoot;
  const started = Date.now();
  const result = await provisionRuntime({
    app: {getPath: () => runtimeRoot},
    fetchImpl: (...args) => fetch(...args),
    manifestPath: path.join(projectRoot, "packaging", "runtime-bootstrap.json"),
    locksDirectory: path.join(projectRoot, "packaging", "locks"),
    log: (level, message) => process.stdout.write("[" + level + "] " + message + "\n")
  });
  process.stdout.write(JSON.stringify({...result, elapsedSeconds: (Date.now() - started) / 1000}, null, 2) + "\n");
}

main().catch((error) => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
