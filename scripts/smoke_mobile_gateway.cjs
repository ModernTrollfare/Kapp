const assert = require("node:assert/strict");
const http = require("node:http");
const path = require("node:path");
const {MobileGateway} = require("../electron/mobile_gateway.cjs");

const ROOT = path.resolve(__dirname, "..");

async function main() {
  const requestedClients = Number(process.argv[process.argv.indexOf("--clients") + 1]);
  const clientCount = Number.isSafeInteger(requestedClients) && requestedClients >= 4 ? requestedClients : 4;
  const startedAt = process.hrtime.bigint();
  const cpuStarted = process.cpuUsage();
  const heapStarted = process.memoryUsage().heapUsed;
  const receivedCommands = [];
  const gateway = new MobileGateway({
    frontendDirectory: path.join(ROOT, "frontend"),
    assetsDirectory: path.join(ROOT, "assets"),
    onCommand: (command) => receivedCommands.push(command),
    onLyrics: async () => ({status: "idle", plainLyrics: null})
  });

  try {
    const info = await gateway.start("127.0.0.1");
    const origin = `http://127.0.0.1:${info.port}`;
    const secret = new URL(info.pairing.url).hash.slice("#pair=".length);

    const page = await request(origin, "GET", "/mobile/");
    assert.equal(page.status, 200);
    assert.match(page.headers["content-security-policy"], /frame-ancestors 'none'/);

    const unauthenticated = await request(origin, "GET", "/mobile/api/lyrics");
    assert.equal(unauthenticated.status, 401);

    const firstPair = await pair(origin, secret);
    assert.match(firstPair.cookie, /kapp_mobile_session=/);
    assert.ok(firstPair.csrf);
    const repeatedPair = await request(origin, "POST", "/mobile/api/pair", {secret: "already-paired"}, firstPair.cookie);
    assert.equal(repeatedPair.status, 200);
    assert.equal(gateway.sessions.size, 1);

    gateway.publishSnapshot({
      epoch: "test-renderer",
      revision: 1,
      emittedAt: new Date().toISOString(),
      connection: "ready",
      active: false,
      current: null,
      player: {phase: "idle", paused: true, ready: false, currentTime: 0, duration: 0},
      queue: [],
      preferences: {audioMode: "cleaned", lyricsEnabled: true, randomPlayback: false},
      recovery: {state: "idle"}
    });

    gateway.publishSnapshot({
      epoch: "test-renderer",
      revision: 2,
      emittedAt: new Date().toISOString(),
      connection: "ready",
      active: true,
      current: {id: 7, title: "First", thumbnailUrl: "https://example.test/first.jpg", duration: 120},
      player: {phase: "playing", paused: false, ready: true, currentTime: 1, duration: 120},
      queue: [{id: 12, title: "Next", performer: "Test"}],
      preferences: {audioMode: "cleaned", lyricsEnabled: true, randomPlayback: false},
      recovery: {state: "idle"}
    });
    const firstArtworkPath = gateway.latestSnapshot.current.thumbnailUrl;
    gateway.publishSnapshot({
      ...gateway.latestSnapshot,
      revision: 3,
      current: {id: 8, title: "Second", thumbnailUrl: "https://example.test/second.jpg", duration: 180}
    });
    const secondArtworkPath = gateway.latestSnapshot.current.thumbnailUrl;
    assert.notEqual(firstArtworkPath, secondArtworkPath, "Artwork proxy URLs change with the current track.");
    assert.match(secondArtworkPath, /^\/mobile\/api\/artwork\/current\?track=/);

    const pairedSessions = [firstPair];
    for (let index = 1; index < clientCount; index += 1) pairedSessions.push(await pair(origin, secret));
    const clients = await Promise.all(pairedSessions.map((paired) => openSse(origin, paired.cookie)));
    await Promise.all(clients.map((client) => client.waitFor("event: snapshot")));
    assert.equal(gateway.clients.size, clientCount, `${clientCount} independently paired portals remain subscribed.`);

    const missingCsrf = await request(origin, "POST", "/mobile/api/commands", {type: "player.pause", payload: {}}, firstPair.cookie);
    assert.equal(missingCsrf.status, 403);
    const unsupported = await request(origin, "POST", "/mobile/api/commands", {type: "app.shutdown", payload: {}}, firstPair.cookie, {"X-Kapp-CSRF": firstPair.csrf});
    assert.equal(unsupported.status, 400);
    const oversized = await request(origin, "POST", "/mobile/api/commands", {type: "queue.add", payload: {url: "https://example.test/" + "x".repeat(17000)}}, firstPair.cookie, {"X-Kapp-CSRF": firstPair.csrf});
    assert.equal(oversized.status, 413);

    const accepted = await request(
      origin,
      "POST",
      "/mobile/api/commands",
      {type: "player.pause", payload: {}},
      firstPair.cookie,
      {"X-Kapp-CSRF": firstPair.csrf}
    );
    assert.equal(accepted.status, 202);
    assert.equal(receivedCommands.length, 1);
    gateway.resolveCommand({commandId: accepted.json.commandId, status: "applied"});
    await clients[0].waitFor("event: command-result");
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.equal(clients[1].has("event: command-result"), false, "Command results are private to the originating session.");

    const extraClientA = await openSse(origin, firstPair.cookie);
    const extraClientB = await openSse(origin, firstPair.cookie);
    assert.equal(gateway.clients.size, clientCount + 1, "A session retains no more than two SSE streams.");
    gateway.publishUnavailable("renderer_reloading");
    await extraClientB.waitFor("event: unavailable");
    extraClientA.close();
    extraClientB.close();

    gateway.closePairing();
    const rejectedPair = await request(origin, "POST", "/mobile/api/pair", {secret});
    assert.equal(rejectedPair.status, 403);

    for (const client of clients) client.close();
    const cpu = process.cpuUsage(cpuStarted);
    const elapsedMs = Number(process.hrtime.bigint() - startedAt) / 1e6;
    const heapDeltaBytes = process.memoryUsage().heapUsed - heapStarted;
    console.log(JSON.stringify({
      result: "passed",
      clients: clientCount,
      elapsedMs: Math.round(elapsedMs * 10) / 10,
      cpuUserMs: Math.round(cpu.user / 100) / 10,
      cpuSystemMs: Math.round(cpu.system / 100) / 10,
      heapDeltaBytes,
      checks: ["pairing", "cookies", "csrf", "allowlist", "body-limit", "sse", "artwork-identity", "per-session-stream-limit", "renderer-unavailable", "targeted-command-results"]
    }, null, 2));
  } finally {
    await gateway.stop();
  }
}

async function pair(origin, secret) {
  const response = await request(origin, "POST", "/mobile/api/pair", {secret});
  assert.equal(response.status, 201);
  const cookies = response.headers["set-cookie"] || [];
  const values = Array.isArray(cookies) ? cookies : [cookies];
  const cookie = values.map((value) => value.split(";", 1)[0]).join("; ");
  const csrfCookie = values.find((value) => value.startsWith("kapp_mobile_csrf="));
  return {cookie, csrf: csrfCookie.split(";", 1)[0].split("=").slice(1).join("=")};
}

function request(origin, method, route, body, cookie = "", headers = {}) {
  const url = new URL(route, origin);
  const payload = body === undefined ? null : Buffer.from(JSON.stringify(body));
  return new Promise((resolve, reject) => {
    const request = http.request(url, {
      method,
      headers: {
        ...(payload ? {"Content-Type": "application/json", "Content-Length": payload.length} : {}),
        ...(cookie ? {Cookie: cookie} : {}),
        ...headers
      }
    }, (response) => {
      const chunks = [];
      response.on("data", (chunk) => chunks.push(chunk));
      response.on("end", () => {
        const text = Buffer.concat(chunks).toString("utf8");
        let json = null;
        try { json = text ? JSON.parse(text) : null; } catch (_) { /* HTML response. */ }
        resolve({status: response.statusCode, headers: response.headers, text, json});
      });
    });
    request.on("error", reject);
    if (payload) request.write(payload);
    request.end();
  });
}

function openSse(origin, cookie) {
  const url = new URL("/mobile/api/events", origin);
  return new Promise((resolve, reject) => {
    const request = http.request(url, {headers: {Cookie: cookie}}, (response) => {
      let output = "";
      const waiters = [];
      response.on("data", (chunk) => {
        output += chunk.toString("utf8");
        for (const waiter of [...waiters]) {
          if (output.includes(waiter.pattern)) {
            waiters.splice(waiters.indexOf(waiter), 1);
            clearTimeout(waiter.timeout);
            waiter.resolve(output);
          }
        }
      });
      resolve({
        waitFor(pattern) {
          if (output.includes(pattern)) return Promise.resolve(output);
          return new Promise((waitResolve, waitReject) => {
            const waiter = {pattern, resolve: waitResolve};
            waiter.timeout = setTimeout(() => {
              waiters.splice(waiters.indexOf(waiter), 1);
              waitReject(new Error(`Timed out waiting for SSE event: ${pattern}`));
            }, 3000);
            waiters.push(waiter);
          });
        },
        has(pattern) { return output.includes(pattern); },
        close() { request.destroy(); response.destroy(); }
      });
    });
    request.on("error", reject);
    request.end();
  });
}

main().catch((error) => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
