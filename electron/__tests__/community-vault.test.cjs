const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");

const modulePath = path.join(__dirname, "../community-vault.cjs");

function encryption() {
  const key = crypto.randomBytes(32);
  return {
    isEncryptionAvailable: () => true,
    getSelectedStorageBackend: () => "keychain",
    encryptString(value) {
      const iv = crypto.randomBytes(12);
      const cipher = crypto.createCipheriv("aes-256-gcm", key, iv);
      return Buffer.concat([iv, cipher.update(value), cipher.final(), cipher.getAuthTag()]);
    },
    decryptString(value) {
      const cipher = crypto.createDecipheriv("aes-256-gcm", key, value.subarray(0, 12));
      cipher.setAuthTag(value.subarray(-16));
      return Buffer.concat([cipher.update(value.subarray(12, -16)), cipher.final()]).toString();
    },
  };
}

async function darwinVault(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "lumina-vault-darwin-"));
  const {createCommunityVault} = require(modulePath);
  const broker = await createCommunityVault({directory, safeStorage: encryption(), platform: "darwin"});
  t.after(async () => {
    await broker.close();
    fs.rmSync(directory, {recursive: true, force: true});
  });
  return {
    directory,
    filename: path.join(directory, "community-accounts.enc"),
    async call(action, source, value) {
      const response = await fetch(broker.env.LUMINA_COMMUNITY_VAULT_URL, {
        method: "POST",
        headers: {"X-Lumina-Vault": broker.env.LUMINA_COMMUNITY_VAULT_TOKEN, "Content-Type": "application/json"},
        body: JSON.stringify({action, source, value}),
      });
      return {status: response.status, body: await response.json()};
    },
  };
}

test("darwin vault reports a corrupted encrypted file and resumes after restoring the known-good file", async t => {
  const { filename, call } = await darwinVault(t);
  const source = "https://registry.example/api/material-registry/v1";
  const value = {refresh_token: "studio_refresh_example"};
  assert.deepEqual(await call("save", source, value), {status: 200, body: {ok: true}});
  const valid = fs.readFileSync(filename);
  const corrupted = valid.subarray(0, 15);
  fs.writeFileSync(filename, corrupted);
  for (const action of ["load", "delete", "save"]) {
    assert.deepEqual(await call(action, source, value), {
      status: 503, body: {error: "Protected storage is unavailable"},
    });
    assert.deepEqual(fs.readFileSync(filename), corrupted);
  }
  fs.writeFileSync(filename, valid);
  assert.deepEqual(await call("load", source), {status: 200, body: {value}});
});

test("overlapping darwin vault deletes and repeated saves preserve independent entries", async t => {
  const { directory, filename, call } = await darwinVault(t);
  const deleted = "https://removed.example/api/material-registry/v1";
  const retained = "https://retained.example/api/material-registry/v1";
  const value = {refresh_token: "studio_refresh_idempotent"};
  const ok = {status: 200, body: {ok: true}};
  assert.deepEqual(await call("save", deleted, value), ok);
  const results = await Promise.all(Array.from({length: 6}, () => [
    call("delete", deleted),
    call("save", retained, value),
  ]).flat());
  for (const result of results) assert.deepEqual(result, ok);
  assert.deepEqual(await call("load", deleted), {status: 200, body: {value: null}});
  assert.deepEqual(await call("load", retained), {status: 200, body: {value}});
  for (const result of await Promise.all([call("delete", retained), call("delete", retained)])) {
    assert.deepEqual(result, ok);
  }
  assert.equal(fs.existsSync(filename), false);
  assert.deepEqual(fs.readdirSync(directory), []);
});

test("vault protects saved device credentials and isolates each source and workspace", async (t) => {
  assert.ok(fs.existsSync(modulePath), "Desktop must own the protected credential store");
  const {createCommunityVault} = require(modulePath);
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "lumina-vault-"));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  const safeStorage = encryption();
  let broker = await createCommunityVault({directory: root, safeStorage});
  const call = async (action, source, value) => {
    const response = await fetch(broker.env.LUMINA_COMMUNITY_VAULT_URL, {
      method: "POST",
      headers: {"X-Lumina-Vault": broker.env.LUMINA_COMMUNITY_VAULT_TOKEN, "Content-Type": "application/json"},
      body: JSON.stringify({action, source, value}),
    });
    return {status: response.status, body: await response.json()};
  };
  const source = "https://registry.example/api/material-registry/v1";
  const value = {refresh_token: "studio_refresh_secret", subject: "user-a", device_id: "device-a"};
  assert.equal((await call("save", source, value)).status, 200);
  assert.deepEqual((await call("load", source)).body.value, value);
  assert.equal((await call("load", "https://other.example/api/material-registry/v1")).body.value, null);
  assert.ok(!fs.readFileSync(path.join(root, "community-accounts.enc")).includes(Buffer.from("studio_refresh_secret")));
  await broker.close();
  broker = await createCommunityVault({directory: root, safeStorage});
  t.after(() => broker.close());
  assert.deepEqual((await call("load", source)).body.value, value);
  assert.equal((await call("delete", source)).status, 200);
  assert.equal((await call("load", source)).body.value, null);
  const other = await createCommunityVault({directory: path.join(root, "instance"), safeStorage});
  t.after(() => other.close());
  assert.notEqual(other.env.LUMINA_COMMUNITY_VAULT_TOKEN, broker.env.LUMINA_COMMUNITY_VAULT_TOKEN);
});

test("vault denies browser origins, unauthenticated requests, and plaintext storage", async (t) => {
  assert.ok(fs.existsSync(modulePath));
  const {createCommunityVault} = require(modulePath);
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "lumina-vault-"));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  const unavailable = await createCommunityVault({directory: root, platform: "linux",
    safeStorage: {...encryption(), getSelectedStorageBackend: () => "basic_text"}});
  assert.deepEqual(unavailable.env, {});
  await unavailable.close();
  const broker = await createCommunityVault({directory: root, platform: "linux", safeStorage: encryption()});
  t.after(() => broker.close());
  for (const headers of [{}, {"X-Lumina-Vault": "é".repeat(64)},
    {Origin: "http://localhost:4174", "X-Lumina-Vault": broker.env.LUMINA_COMMUNITY_VAULT_TOKEN}]) {
    const response = await fetch(broker.env.LUMINA_COMMUNITY_VAULT_URL, {
      method: "POST", headers, body: JSON.stringify({action: "load", source: "https://example.com"}),
    });
    assert.equal(response.status, 403);
  }
});

test("an unavailable OS credential service leaves local Studio usable", async () => {
  const {createCommunityVault} = require(modulePath);
  for (const platform of ["linux", "win32"]) {
    const broker = await createCommunityVault({directory: "/unused", platform, safeStorage: {
      isEncryptionAvailable() { throw new Error("OS service is unavailable"); },
    }});
    assert.deepEqual(broker.env, {});
    await broker.close();
  }
});

test("macOS defers Keychain probes until credential encryption or decryption is required", async (t) => {
  const {createCommunityVault} = require(modulePath);
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "lumina-vault-darwin-"));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));

  const backing = encryption();
  let availabilityChecks = 0;
  let backendChecks = 0;
  let mode = "available";
  const safeStorage = {
    isEncryptionAvailable() {
      availabilityChecks += 1;
      if (mode === "throw-check") throw new Error("SecKeychainFindGenericPassword blocked: secret-keychain-detail");
      return mode !== "unavailable";
    },
    getSelectedStorageBackend() {
      backendChecks += 1;
      return mode === "basic-text" ? "basic_text" : "keychain";
    },
    encryptString(value) {
      if (mode === "throw-encrypt") throw new Error("Keychain write failed: secret-encrypt-detail");
      return backing.encryptString(value);
    },
    decryptString(value) {
      if (mode === "throw-decrypt") throw new Error("Keychain read failed: secret-decrypt-detail");
      return backing.decryptString(value);
    },
  };

  const broker = await createCommunityVault({directory: root, safeStorage, platform: "darwin"});
  t.after(() => broker.close());
  assert.match(broker.env.LUMINA_COMMUNITY_VAULT_URL || "", /^http:\/\/127\.0\.0\.1:\d+\/$/);
  assert.match(broker.env.LUMINA_COMMUNITY_VAULT_TOKEN || "", /^[a-f0-9]{64}$/);
  assert.equal(availabilityChecks, 0, "startup on darwin must never probe safeStorage");
  assert.equal(backendChecks, 0, "startup on darwin must never query storage backend");

  const call = async (action, source, value) => {
    const response = await fetch(broker.env.LUMINA_COMMUNITY_VAULT_URL, {
      method: "POST",
      headers: {"X-Lumina-Vault": broker.env.LUMINA_COMMUNITY_VAULT_TOKEN, "Content-Type": "application/json"},
      body: JSON.stringify({action, source, value}),
    });
    const raw = await response.text();
    return {status: response.status, raw, body: JSON.parse(raw)};
  };

  const source = "https://registry.example/api/material-registry/v1";
  const value = {refresh_token: "studio_refresh_secret", subject: "user-mac", device_id: "device-mac"};
  const encryptedFile = path.join(root, "community-accounts.enc");

  assert.deepEqual(await call("load", source), {
    status: 200,
    raw: JSON.stringify({value: null}),
    body: {value: null},
  });
  assert.deepEqual(await call("delete", source), {
    status: 200,
    raw: JSON.stringify({ok: true}),
    body: {ok: true},
  });
  assert.equal(availabilityChecks, 0, "load/delete without community-accounts.enc must not touch safeStorage");
  assert.equal(backendChecks, 0);
  assert.equal(fs.existsSync(encryptedFile), false);

  mode = "unavailable";
  const unavailableSave = await call("save", source, value);
  assert.equal(availabilityChecks, 1, "save must check safeStorage availability");
  assert.equal(unavailableSave.status, 503);
  assert.deepEqual(unavailableSave.body, {error: "Protected storage is unavailable"});
  assert.equal(fs.existsSync(encryptedFile), false);

  mode = "throw-check";
  const throwingSave = await call("save", source, value);
  assert.equal(availabilityChecks, 2);
  assert.equal(throwingSave.status, 503);
  assert.deepEqual(throwingSave.body, {error: "Protected storage is unavailable"});
  assert.ok(!throwingSave.raw.includes("secret-keychain-detail"));
  assert.equal(fs.existsSync(encryptedFile), false);

  mode = "throw-encrypt";
  const throwingEncryptSave = await call("save", source, value);
  assert.equal(throwingEncryptSave.status, 503);
  assert.deepEqual(throwingEncryptSave.body, {error: "Protected storage is unavailable"});
  assert.ok(!throwingEncryptSave.raw.includes("secret-encrypt-detail"));
  assert.equal(fs.existsSync(encryptedFile), false);

  mode = "available";
  const saved = await call("save", source, value);
  assert.equal(saved.status, 200);
  assert.deepEqual(saved.body, {ok: true});
  assert.equal(fs.existsSync(encryptedFile), true);
  const ciphertext = fs.readFileSync(encryptedFile);
  assert.ok(!ciphertext.includes(Buffer.from("studio_refresh_secret")));

  const loaded = await call("load", source);
  assert.equal(loaded.status, 200);
  assert.deepEqual(loaded.body, {value});

  for (const failureMode of ["unavailable", "basic-text", "throw-check", "throw-decrypt"]) {
    mode = failureMode;
    const failedLoad = await call("load", source);
    assert.equal(failedLoad.status, 503);
    assert.deepEqual(failedLoad.body, {error: "Protected storage is unavailable"});
    assert.ok(!failedLoad.raw.includes("studio_refresh_secret"));
    assert.ok(!failedLoad.raw.includes("secret-"));
    assert.ok(!failedLoad.raw.includes(ciphertext.toString("hex")));
    assert.ok(!failedLoad.raw.includes(ciphertext.toString("base64")));
  }

  mode = "available";
  const deleted = await call("delete", source);
  assert.equal(deleted.status, 200);
  assert.deepEqual(deleted.body, {ok: true});
  assert.equal(fs.existsSync(encryptedFile), false, "deleting the last credential removes community-accounts.enc");

  const checksAfterDelete = availabilityChecks;
  const loadAfterDelete = await call("load", source);
  assert.equal(loadAfterDelete.status, 200);
  assert.deepEqual(loadAfterDelete.body, {value: null});
  assert.equal(availabilityChecks, checksAfterDelete, "subsequent load after deleting last credential must not touch safeStorage");

  const missingStorage = await createCommunityVault({directory: root, safeStorage: null, platform: "darwin"});
  assert.deepEqual(missingStorage.env, {});
  await missingStorage.close();
});
