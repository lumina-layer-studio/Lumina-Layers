"use strict";
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

async function createCommunityVault({directory, safeStorage, platform = process.platform}) {
  const unavailable = () => ({env: {}, close: async () => {}});
  if (!safeStorage) return unavailable();
  const hasProtectedStorage = () => {
    try {
      return Boolean(
        safeStorage
        && safeStorage.isEncryptionAvailable()
        && safeStorage.getSelectedStorageBackend?.() !== "basic_text"
      );
    } catch {
      return false;
    }
  };
  // macOS ad-hoc builds must not touch safeStorage during startup: probing Keychain
  // synchronously before windows appear can block on a legacy SecurityAgent prompt.
  if (platform !== "darwin" && !hasProtectedStorage()) {
    return unavailable();
  }
  const filename = path.join(directory, "community-accounts.enc");
  const secret = crypto.randomBytes(32).toString("hex");
  const server = http.createServer(async (request, response) => {
    const send = (status, body) => {
      response.writeHead(status, {"Content-Type": "application/json", "Cache-Control": "no-store"});
      response.end(JSON.stringify(body));
    };
    const supplied = request.headers["x-lumina-vault"];
    if (request.method !== "POST" || request.url !== "/" || request.headers.origin !== undefined
        || typeof supplied !== "string" || !/^[a-f0-9]{64}$/.test(supplied)
        || !crypto.timingSafeEqual(Buffer.from(supplied), Buffer.from(secret))) {
      send(403, {error: "Denied"}); return;
    }
    try {
      let body = "";
      for await (const part of request) {
        body += part;
        if (body.length > 16384) { send(413, {error: "Too large"}); return; }
      }
      const {action, source, value} = JSON.parse(body);
      if (typeof source !== "string") { send(400, {error: "Invalid source"}); return; }
      const url = new URL(source);
      if (source.length > 2048 || url.username || url.password || url.search || url.hash
          || (url.protocol !== "https:" && !(url.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname)))) {
        send(400, {error: "Invalid source"}); return;
      }
      if (!["load", "save", "delete"].includes(action)) {
        send(400, {error: "Invalid action"}); return;
      }
      if (action === "save" && (!value || typeof value !== "object" || typeof value.refresh_token !== "string"
          || !value.refresh_token.startsWith("studio_refresh_") || value.refresh_token.length > 128)) {
        send(400, {error: "Invalid credential"}); return;
      }
      const hasSavedEntries = fs.existsSync(filename);
      if (!hasSavedEntries) {
        if (action === "load") { send(200, {value: null}); return; }
        if (action === "delete") { send(200, {ok: true}); return; }
      }
      if (!hasProtectedStorage()) {
        send(503, {error: "Protected storage is unavailable"}); return;
      }
      const key = crypto.createHash("sha256").update(source).digest("hex");
      let entries = {};
      if (hasSavedEntries) {
        entries = JSON.parse(safeStorage.decryptString(fs.readFileSync(filename)));
        if (!entries || typeof entries !== "object" || Array.isArray(entries)) {
          send(503, {error: "Protected storage is unavailable"}); return;
        }
      }
      if (action === "load") { send(200, {value: entries[key] || null}); return; }
      if (action === "save") {
        entries[key] = value;
      } else {
        delete entries[key];
        if (Object.keys(entries).length === 0) {
          if (fs.existsSync(filename)) fs.unlinkSync(filename);
          send(200, {ok: true});
          return;
        }
      }
      fs.mkdirSync(directory, {recursive: true, mode: 0o700});
      const temporary = filename + "." + crypto.randomBytes(8).toString("hex") + ".tmp";
      try {
        fs.writeFileSync(temporary, safeStorage.encryptString(JSON.stringify(entries)), {mode: 0o600, flag: "wx"});
        fs.renameSync(temporary, filename);
      } finally {
        if (fs.existsSync(temporary)) fs.unlinkSync(temporary);
      }
      send(200, {ok: true});
    } catch {
      // Never return credential text, file contents or OS secret-store errors.
      send(503, {error: "Protected storage is unavailable"});
    }
  });
  server.requestTimeout = 5000;
  server.headersTimeout = 5000;
  try {
    await new Promise((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
  } catch { return unavailable(); }
  server.unref();
  return {
    env: {
      LUMINA_COMMUNITY_VAULT_URL: `http://127.0.0.1:${server.address().port}/`,
      LUMINA_COMMUNITY_VAULT_TOKEN: secret,
    },
    close: () => new Promise((resolve) => { server.close(resolve); server.closeAllConnections(); }),
  };
}

module.exports = {createCommunityVault};
