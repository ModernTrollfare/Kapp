const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const QRCodeCore = require("qrcode/lib/core/qrcode");
const QRCodeSvg = require("qrcode/lib/renderer/svg-tag");

const PAIRING_TTL_MS = 120000;
const HEARTBEAT_MS = 15000;
const MAX_BODY_BYTES = 16 * 1024;
const MAX_SSE_CLIENTS = 64;
const MAX_SSE_PER_SESSION = 2;
const MAX_PENDING_RESULTS = 16;
const ALLOWED_COMMANDS = new Set([
  "player.pause",
  "player.resume",
  "player.skip",
  "player.reload",
  "preferences.setAudioMode",
  "preferences.setLyricsEnabled",
  "preferences.setRandomPlayback",
  "queue.add",
  "queue.remove",
  "queue.clear"
]);

class MobileGateway {
  constructor({frontendDirectory, assetsDirectory, fetchImpl = global.fetch, onCommand, onLyrics, log = () => {}}) {
    this.frontendDirectory = frontendDirectory;
    this.assetsDirectory = assetsDirectory;
    this.fetchImpl = fetchImpl;
    this.onCommand = onCommand;
    this.onLyrics = onLyrics;
    this.log = log;
    this.server = null;
    this.address = "";
    this.port = 0;
    this.sessions = new Map();
    this.clients = new Map();
    this.commands = new Map();
    this.latestSnapshot = null;
    this.artworkUrl = "";
    this.rendererAvailable = false;
    this.pairing = null;
    this.pairingTimer = null;
    this.heartbeatTimer = null;
    this.queueAddsInFlight = 0;
    this.onPairingUpdate = null;
  }

  async start(address) {
    if (this.server && this.address === address) {
      await this.openPairing();
      return this.info();
    }
    if (this.server) await this.stop();
    this.address = address;
    this.server = http.createServer((request, response) => {
      void this.handleRequest(request, response).catch((error) => {
        this.log("error", "Mobile gateway request failed: " + (error.stack || error));
        if (!response.headersSent) this.sendJson(response, error.statusCode || 500, {error: error.statusCode ? error.message : "Mobile portal request failed."});
        else response.destroy();
      });
    });
    this.server.on("clientError", (_error, socket) => socket.destroy());
    await new Promise((resolve, reject) => {
      this.server.once("error", reject);
      this.server.listen(0, address, () => {
        this.server.off("error", reject);
        resolve();
      });
    });
    this.port = this.server.address().port;
    this.heartbeatTimer = setInterval(() => this.heartbeat(), HEARTBEAT_MS);
    this.log("info", `Mobile gateway listening on ${this.address}:${this.port}`);
    await this.openPairing();
    return this.info();
  }

  async stop() {
    this.closePairing();
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
    for (const client of this.clients.values()) client.response.destroy();
    this.clients.clear();
    this.sessions.clear();
    for (const command of this.commands.values()) clearTimeout(command.timeout);
    this.commands.clear();
    this.queueAddsInFlight = 0;
    const server = this.server;
    this.server = null;
    this.address = "";
    this.port = 0;
    if (server) await new Promise((resolve) => server.close(() => resolve()));
  }

  async openPairing() {
    if (!this.server) throw new Error("Mobile gateway is not listening.");
    await this.rotatePairing();
    if (this.pairingTimer) clearInterval(this.pairingTimer);
    this.pairingTimer = setInterval(() => void this.rotatePairing(), PAIRING_TTL_MS);
    return this.info();
  }

  closePairing() {
    if (this.pairingTimer) clearInterval(this.pairingTimer);
    this.pairingTimer = null;
    this.pairing = null;
    this.emitPairingUpdate();
  }

  async rotatePairing() {
    const secret = crypto.randomBytes(24).toString("base64url");
    const expiresAt = Date.now() + PAIRING_TTL_MS;
    const url = `http://${this.address}:${this.port}/mobile/#pair=${secret}`;
    const svg = QRCodeSvg.render(QRCodeCore.create(url, {errorCorrectionLevel: "M"}), {
      errorCorrectionLevel: "M",
      margin: 2,
      width: 320,
      color: {dark: "#111111", light: "#ffffff"}
    });
    const qrDataUrl = "data:image/svg+xml;base64," + Buffer.from(svg).toString("base64");
    this.pairing = {secret, expiresAt, url, qrDataUrl};
    this.emitPairingUpdate();
  }

  emitPairingUpdate() {
    if (this.onPairingUpdate) this.onPairingUpdate(this.info());
  }

  info() {
    return {
      listening: Boolean(this.server),
      address: this.address,
      port: this.port,
      pairedSessions: this.sessions.size,
      pairing: this.pairing ? {
        expiresAt: new Date(this.pairing.expiresAt).toISOString(),
        url: this.pairing.url,
        qrDataUrl: this.pairing.qrDataUrl
      } : null
    };
  }

  publishSnapshot(snapshot) {
    const current = snapshot && snapshot.current;
    this.artworkUrl = current && (current.thumbnailUrl || current.thumbnail_url) || "";
    this.latestSnapshot = sanitizeSnapshot(snapshot);
    this.rendererAvailable = true;
    for (const client of this.clients.values()) this.sendEvent(client, "snapshot", this.latestSnapshot, eventId(this.latestSnapshot));
  }

  publishClock(clock) {
    const safeClock = sanitizeClock(clock);
    for (const client of this.clients.values()) this.sendEvent(client, "clock", safeClock, eventId(safeClock));
  }

  publishUnavailable(reason = "renderer_unavailable") {
    this.rendererAvailable = false;
    for (const client of this.clients.values()) this.sendEvent(client, "unavailable", {reason});
  }

  resolveCommand(result) {
    const pending = this.commands.get(result.commandId);
    if (!pending) return;
    clearTimeout(pending.timeout);
    this.commands.delete(result.commandId);
    if (pending.type === "queue.add") this.queueAddsInFlight = Math.max(0, this.queueAddsInFlight - 1);
    const session = this.sessions.get(pending.sessionId);
    if (!session) return;
    if (pending.type === "queue.add") session.queueAddInFlight = false;
    const payload = {
      commandId: result.commandId,
      status: ["applied", "noop", "rejected"].includes(result.status) ? result.status : "rejected",
      reason: typeof result.reason === "string" ? result.reason.slice(0, 500) : undefined
    };
    const sessionClients = [...this.clients.values()].filter((client) => client.sessionId === pending.sessionId);
    for (const client of sessionClients) this.sendCommandResult(client, payload);
  }

  async handleRequest(request, response) {
    const url = new URL(request.url, `http://${request.headers.host || "localhost"}`);
    this.applySecurityHeaders(response);
    if (request.method === "GET" && ["/mobile", "/mobile/", "/mobile/mobile.html"].includes(url.pathname)) {
      return this.sendFile(response, path.join(this.frontendDirectory, "mobile.html"), "text/html; charset=utf-8");
    }
    if (request.method === "GET" && url.pathname === "/mobile/mobile.css") {
      return this.sendFile(response, path.join(this.frontendDirectory, "mobile.css"), "text/css; charset=utf-8");
    }
    if (request.method === "GET" && url.pathname === "/mobile/mobile.js") {
      return this.sendFile(response, path.join(this.frontendDirectory, "mobile.js"), "text/javascript; charset=utf-8");
    }
    if (request.method === "GET" && url.pathname === "/mobile/assets/placeholder-note.svg") {
      return this.sendFile(response, path.join(this.assetsDirectory, "placeholder-note.svg"), "image/svg+xml");
    }
    if (request.method === "POST" && url.pathname === "/mobile/api/pair") return this.handlePair(request, response);

    const session = this.authenticate(request);
    if (!session) return this.sendJson(response, 401, {error: "Pair this browser with Kapp first."});
    if (request.method === "GET" && url.pathname === "/mobile/api/events") return this.handleEvents(request, response, session);
    if (request.method === "GET" && url.pathname === "/mobile/api/artwork/current") return this.handleArtwork(response);
    if (request.method === "GET" && url.pathname === "/mobile/api/lyrics") return this.handleLyrics(response, url.searchParams.get("refresh") === "1");
    if (request.method === "POST" && url.pathname === "/mobile/api/commands") return this.handleCommand(request, response, session);
    return this.sendJson(response, 404, {error: "Not found."});
  }

  async handlePair(request, response) {
    const existing = this.authenticate(request);
    if (existing) return this.sendJson(response, 200, {status: "paired"});
    const body = await readJson(request);
    if (!this.pairing || Date.now() >= this.pairing.expiresAt || !timingSafeEqual(body.secret, this.pairing.secret)) {
      return this.sendJson(response, 403, {error: "This pairing code has expired. Open the phone panel in Kapp again."});
    }
    const id = crypto.randomUUID();
    const token = crypto.randomBytes(32).toString("base64url");
    const csrf = crypto.randomBytes(24).toString("base64url");
    this.sessions.set(id, {id, tokenHash: hash(token), csrf, rate: []});
    response.setHeader("Set-Cookie", [
      `kapp_mobile_session=${id}.${token}; Path=/mobile; HttpOnly; SameSite=Strict`,
      `kapp_mobile_csrf=${csrf}; Path=/mobile; SameSite=Strict`
    ]);
    this.sendJson(response, 201, {status: "paired"});
  }

  handleEvents(request, response, session) {
    if (this.clients.size >= MAX_SSE_CLIENTS) return this.sendJson(response, 503, {error: "The mobile portal is busy."});
    const sameSession = [...this.clients.values()].filter((client) => client.sessionId === session.id);
    while (sameSession.length >= MAX_SSE_PER_SESSION) {
      const oldest = sameSession.shift();
      oldest.response.destroy();
      this.clients.delete(oldest.id);
    }
    response.writeHead(200, {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
      "X-Accel-Buffering": "no"
    });
    response.write(": connected\n\n");
    const client = {id: crypto.randomUUID(), sessionId: session.id, response, blocked: false, latest: null, results: []};
    this.clients.set(client.id, client);
    request.on("close", () => this.clients.delete(client.id));
    response.on("drain", () => this.flushClient(client));
    if (this.rendererAvailable && this.latestSnapshot) this.sendEvent(client, "snapshot", this.latestSnapshot, eventId(this.latestSnapshot));
    else this.sendEvent(client, "unavailable", {reason: "renderer_starting"});
  }

  async handleCommand(request, response, session) {
    if (!this.checkCsrf(request, session)) return this.sendJson(response, 403, {error: "Invalid request token."});
    if (!consumeRate(session)) return this.sendJson(response, 429, {error: "Too many control requests."});
    const body = await readJson(request);
    const error = validateCommand(body);
    if (error) return this.sendJson(response, 400, {error});
    if (body.type === "queue.add") {
      if (session.queueAddInFlight) return this.sendJson(response, 409, {error: "This device is already resolving a track."});
      if (this.queueAddsInFlight >= 2) return this.sendJson(response, 429, {error: "Kapp is already resolving other tracks."});
      session.queueAddInFlight = true;
      this.queueAddsInFlight += 1;
    }
    const commandId = crypto.randomUUID();
    const command = {
      commandId,
      type: body.type,
      payload: body.payload || {},
      expectedTrackId: body.expectedTrackId ?? null
    };
    const timeout = setTimeout(() => {
      this.resolveCommand({commandId, status: "rejected", reason: "The player did not finish the command in time."});
    }, body.type === "queue.add" ? 90000 : 30000);
    this.commands.set(commandId, {sessionId: session.id, type: body.type, timeout});
    try {
      this.onCommand(command);
    } catch (error) {
      this.commands.delete(commandId);
      clearTimeout(timeout);
      if (body.type === "queue.add") {
        session.queueAddInFlight = false;
        this.queueAddsInFlight = Math.max(0, this.queueAddsInFlight - 1);
      }
      return this.sendJson(response, 503, {error: "The player is not available."});
    }
    this.sendJson(response, 202, {commandId, status: "accepted"});
  }

  async handleLyrics(response, refresh) {
    if (!this.onLyrics) return this.sendJson(response, 404, {error: "Lyrics are unavailable."});
    try {
      this.sendJson(response, 200, await this.onLyrics(refresh));
    } catch (error) {
      this.sendJson(response, 502, {error: String(error.message || error)});
    }
  }

  async handleArtwork(response) {
    const artworkUrl = this.artworkUrl;
    if (!artworkUrl || !/^https:\/\//i.test(artworkUrl)) return this.sendFile(response, path.join(this.assetsDirectory, "placeholder-note.svg"), "image/svg+xml");
    try {
      const upstream = await this.fetchImpl(artworkUrl, {redirect: "follow"});
      if (!upstream.ok) throw new Error(`Thumbnail request failed: ${upstream.status}`);
      const bytes = Buffer.from(await upstream.arrayBuffer());
      if (bytes.length > 5 * 1024 * 1024) throw new Error("Thumbnail is too large.");
      response.writeHead(200, {"Content-Type": upstream.headers.get("content-type") || "image/jpeg", "Cache-Control": "no-store"});
      response.end(bytes);
    } catch (_) {
      this.sendFile(response, path.join(this.assetsDirectory, "placeholder-note.svg"), "image/svg+xml");
    }
  }

  authenticate(request) {
    const cookies = parseCookies(request.headers.cookie || "");
    const value = cookies.kapp_mobile_session;
    if (!value) return null;
    const separator = value.indexOf(".");
    if (separator < 1) return null;
    const id = value.slice(0, separator);
    const token = value.slice(separator + 1);
    const session = this.sessions.get(id);
    return session && timingSafeEqual(hash(token), session.tokenHash) ? session : null;
  }

  checkCsrf(request, session) {
    const cookies = parseCookies(request.headers.cookie || "");
    const header = request.headers["x-kapp-csrf"];
    return timingSafeEqual(header, session.csrf) && timingSafeEqual(cookies.kapp_mobile_csrf, session.csrf);
  }

  sendCommandResult(client, payload) {
    if (!client.blocked) return this.sendEvent(client, "command-result", payload);
    client.results.push(payload);
    if (client.results.length > MAX_PENDING_RESULTS) client.response.destroy();
  }

  sendEvent(client, type, payload, id = "") {
    if (!this.clients.has(client.id)) return;
    const message = `${id ? `id: ${id}\n` : ""}event: ${type}\ndata: ${JSON.stringify(payload)}\n\n`;
    if (client.blocked) {
      if (type === "snapshot" || type === "clock" || type === "unavailable") client.latest = message;
      return;
    }
    client.blocked = !client.response.write(message);
  }

  flushClient(client) {
    if (!this.clients.has(client.id)) return;
    client.blocked = false;
    while (client.results.length && !client.blocked) {
      const result = client.results.shift();
      this.sendEvent(client, "command-result", result);
    }
    if (!client.blocked && client.latest) {
      const message = client.latest;
      client.latest = null;
      client.blocked = !client.response.write(message);
    }
  }

  heartbeat() {
    for (const client of this.clients.values()) {
      if (!client.blocked) client.blocked = !client.response.write(": heartbeat\n\n");
    }
  }

  sendFile(response, filePath, contentType) {
    if (!fs.existsSync(filePath)) return this.sendJson(response, 404, {error: "Not found."});
    response.writeHead(200, {"Content-Type": contentType, "Cache-Control": "no-store"});
    fs.createReadStream(filePath).pipe(response);
  }

  sendJson(response, status, payload) {
    response.writeHead(status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"});
    response.end(JSON.stringify(payload));
  }

  applySecurityHeaders(response) {
    response.setHeader("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data: https:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
    response.setHeader("X-Content-Type-Options", "nosniff");
    response.setHeader("Referrer-Policy", "no-referrer");
    response.setHeader("X-Frame-Options", "DENY");
    response.setHeader("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  }
}

function validateCommand(body) {
  if (!body || typeof body !== "object" || !ALLOWED_COMMANDS.has(body.type)) return "Unsupported mobile command.";
  const payload = body.payload || {};
  if (body.expectedTrackId != null && !Number.isSafeInteger(body.expectedTrackId)) return "Invalid track identifier.";
  if (body.type === "queue.add") {
    if (typeof payload.url !== "string" || !payload.url.trim() || payload.url.length > 2048) return "Enter a valid media URL.";
  }
  if (body.type === "queue.remove" && !Number.isSafeInteger(payload.id)) return "Invalid queue item.";
  if (body.type === "preferences.setAudioMode" && !["cleaned", "original"].includes(payload.value)) return "Invalid audio mode.";
  if (["preferences.setLyricsEnabled", "preferences.setRandomPlayback"].includes(body.type) && typeof payload.value !== "boolean") return "Invalid preference value.";
  return "";
}

function consumeRate(session) {
  const cutoff = Date.now() - 5000;
  session.rate = session.rate.filter((time) => time >= cutoff);
  if (session.rate.length >= 20) return false;
  session.rate.push(Date.now());
  return true;
}

function sanitizeSnapshot(snapshot) {
  const copy = JSON.parse(JSON.stringify(snapshot || {}));
  if (copy.current) {
    const artworkKey = hash(`${copy.current.id || "current"}|${copy.current.thumbnailUrl || copy.current.thumbnail_url || "placeholder"}`).slice(0, 16);
    copy.current.thumbnailUrl = `/mobile/api/artwork/current?track=${artworkKey}`;
    delete copy.current.thumbnail_url;
  }
  return copy;
}

function sanitizeClock(clock) {
  return {
    epoch: String(clock.epoch || ""),
    revision: Number(clock.revision || 0),
    emittedAt: String(clock.emittedAt || new Date().toISOString()),
    currentTime: Math.max(0, Number(clock.currentTime || 0)),
    duration: Math.max(0, Number(clock.duration || 0)),
    paused: Boolean(clock.paused),
    ready: Boolean(clock.ready)
  };
}

function eventId(payload) {
  return payload && payload.epoch ? `${payload.epoch}:${payload.revision || 0}` : "";
}

function hash(value) {
  return crypto.createHash("sha256").update(String(value)).digest("base64url");
}

function timingSafeEqual(left, right) {
  if (typeof left !== "string" || typeof right !== "string") return false;
  const a = Buffer.from(left);
  const b = Buffer.from(right);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function parseCookies(value) {
  return Object.fromEntries(value.split(";").map((part) => part.trim()).filter(Boolean).map((part) => {
    const separator = part.indexOf("=");
    return separator < 0 ? [part, ""] : [part.slice(0, separator), part.slice(separator + 1)];
  }));
}

function readJson(request) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    let tooLarge = false;
    request.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        tooLarge = true;
      } else if (!tooLarge) chunks.push(chunk);
    });
    request.on("end", () => {
      if (tooLarge) {
        reject(Object.assign(new Error("Request body is too large."), {statusCode: 413}));
        return;
      }
      try {
        resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString("utf8")) : {});
      } catch (_) {
        reject(Object.assign(new Error("Invalid JSON body."), {statusCode: 400}));
      }
    });
    request.on("error", reject);
  });
}

module.exports = {MobileGateway, ALLOWED_COMMANDS};
