const fs = require('node:fs');
const path = require('node:path');
const { createHash, randomBytes, randomUUID } = require('node:crypto');
const { isTrustedMainFrameSender } = require('./generated-file-directory.cjs');
const { atomicWrite } = require('./projects.cjs');

const LIBRARY_SCHEMA_VERSION = 1;
const IMAGE_IMPORT_PROTOCOL = 1;
const MAX_REQUEST_JSON_BYTES = 64 * 1024;
const MAX_IMPORT_IMAGE_BYTES = 64 * 1024 * 1024;
const REQUEST_ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const RUNTIME_KEY_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/;
const INSTANCE_ID_RE = /^[a-zA-Z0-9._:-]{1,128}$/;
const NONCE_RE = /^[a-zA-Z0-9._:-]{8,128}$/;
const SHA256_RE = /^[0-9a-f]{64}$/i;

const SUPPORTED_IMAGE_IMPORT_MODES = Object.freeze({
  flat: Object.freeze(['png', 'jpeg', 'webp']),
  cloisonne: Object.freeze(['png', 'jpeg', 'webp']),
  vector: Object.freeze(['svg']),
});

const TERMINAL_STATES = new Set(['opened', 'cancelled', 'failed']);

function createLibrarySessionToken() {
  return randomBytes(32).toString('hex');
}

function isManagedRuntimeEnv(env = process.env) {
  return (
    typeof env.LUMINA_MANAGED_USER_DATA === 'string' &&
    path.isAbsolute(env.LUMINA_MANAGED_USER_DATA) &&
    typeof env.LUMINA_MANAGED_RUNTIME_KEY === 'string' &&
    RUNTIME_KEY_RE.test(env.LUMINA_MANAGED_RUNTIME_KEY) &&
    !env.LUMINA_MANAGED_RUNTIME_KEY.includes('..')
  );
}

function resolveLibraryRoot({ app, env = process.env }) {
  if (typeof env.LUMINA_LIBRARY_ROOT === 'string' && path.isAbsolute(env.LUMINA_LIBRARY_ROOT)) {
    return path.normalize(env.LUMINA_LIBRARY_ROOT);
  }
  const baseRoot = isManagedRuntimeEnv(env)
    ? path.normalize(env.LUMINA_MANAGED_USER_DATA)
    : app.getPath('userData');
  return path.join(baseRoot, 'library', `v${LIBRARY_SCHEMA_VERSION}`);
}

function parseImageImportFromArgv(argv) {
  if (!Array.isArray(argv)) return null;
  const idx = argv.indexOf('--new-from-image');
  if (idx < 0 || typeof argv[idx + 1] !== 'string') return null;
  const requestId = argv[idx + 1].trim();
  if (!requestId) return null;
  const targetRuntimeKey = readFlagValue(argv, '--target-runtime-key');
  const targetInstanceId = readFlagValue(argv, '--target-instance-id');
  return {
    requestId,
    ...(targetRuntimeKey ? { targetRuntimeKey } : {}),
    ...(targetInstanceId ? { targetInstanceId } : {}),
  };
}

function readFlagValue(argv, flag) {
  if (!Array.isArray(argv)) return undefined;
  const idx = argv.indexOf(flag);
  if (idx < 0 || typeof argv[idx + 1] !== 'string') return undefined;
  const val = argv[idx + 1].trim();
  return val || undefined;
}

function validateTargetInstance({
  targetRuntimeKey,
  targetInstanceId,
  currentRuntimeKey,
  currentInstanceId,
}) {
  if (targetRuntimeKey !== undefined && targetRuntimeKey !== null && targetRuntimeKey !== '') {
    if (!currentRuntimeKey || targetRuntimeKey !== currentRuntimeKey) {
      return {
        ok: false,
        code: 'target_instance_mismatch',
        error: `Target runtimeKey mismatch (expected ${targetRuntimeKey}, got ${currentRuntimeKey || 'standalone'})`,
      };
    }
  }
  if (targetInstanceId !== undefined && targetInstanceId !== null && targetInstanceId !== '') {
    if (!currentInstanceId || targetInstanceId !== currentInstanceId) {
      return {
        ok: false,
        code: 'target_instance_mismatch',
        error: `Target instanceId mismatch (expected ${targetInstanceId}, got ${currentInstanceId || 'none'})`,
      };
    }
  }
  return { ok: true };
}

function detectImageFormatFromBytes(bytes, filename = '') {
  if (!(bytes instanceof Uint8Array) || bytes.byteLength < 8) return null;
  // PNG magic
  if (
    bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47 &&
    bytes[4] === 0x0d && bytes[5] === 0x0a && bytes[6] === 0x1a && bytes[7] === 0x0a
  ) {
    return { format: 'png', mimeType: 'image/png' };
  }
  // JPEG magic
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return { format: 'jpeg', mimeType: 'image/jpeg' };
  }
  // WebP magic: RIFF....WEBP
  if (
    bytes.byteLength >= 12 &&
    bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46 &&
    bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50
  ) {
    return { format: 'webp', mimeType: 'image/webp' };
  }
  // SVG envelope check (only if filename ends with .svg)
  if (/\.svg$/i.test(filename)) {
    const decoder = new TextDecoder('utf-8', { fatal: false });
    const prefix = decoder.decode(bytes.subarray(0, 1024)).replace(/^\s*(?:<\?xml\s+[^?]*\?>\s*)?/, '');
    if (/^<svg(?=[\s/>])/i.test(prefix)) {
      return { format: 'svg', mimeType: 'image/svg+xml' };
    }
  }
  return null;
}

function isInsideDirectory(candidate, root) {
  const rel = path.relative(path.resolve(root), path.resolve(candidate));
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}

async function readVerifiedImageFile(sourcePath, expectedSha256, allowedFormats) {
  if (typeof sourcePath !== 'string' || !path.isAbsolute(sourcePath) || sourcePath.includes('\0')) {
    throw new Error('Image source path must be an absolute local path');
  }
  const handle = await fs.promises.open(sourcePath, 'r');
  try {
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size <= 0 || stat.size > MAX_IMPORT_IMAGE_BYTES) {
      throw new Error('Image source file is missing, empty, or exceeds size limit');
    }
    const buffer = Buffer.allocUnsafe(stat.size);
    let offset = 0;
    while (offset < stat.size) {
      const { bytesRead } = await handle.read(buffer, offset, stat.size - offset, offset);
      if (bytesRead <= 0) break;
      offset += bytesRead;
    }
    if (offset !== stat.size) {
      throw new Error('Image source file changed size during read');
    }
    const sha256 = createHash('sha256').update(buffer).digest('hex');
    if (expectedSha256 && sha256.toLowerCase() !== expectedSha256.toLowerCase()) {
      throw new Error('Image source SHA-256 mismatch');
    }
    const detected = detectImageFormatFromBytes(buffer, path.basename(sourcePath));
    if (!detected || !allowedFormats.includes(detected.format)) {
      throw new Error('Image format is unsupported for the requested workflow mode');
    }
    return {
      bytes: new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength),
      sha256,
      format: detected.format,
      mimeType: detected.mimeType,
      filename: path.basename(sourcePath),
    };
  } finally {
    await handle.close();
  }
}

function createLauncherBridgeHost({
  app,
  ipcMain,
  getWindow,
  getTrustedUrl,
  getBackendOrigin,
  getInstanceId,
  librarySessionToken,
  fetchImpl = globalThis.fetch,
  env = process.env,
}) {
  const managed = isManagedRuntimeEnv(env);
  const currentRuntimeKey = managed ? env.LUMINA_MANAGED_RUNTIME_KEY : null;
  const libraryRoot = resolveLibraryRoot({ app, env });
  const managedBridgeRoot = managed
    ? path.join(path.normalize(env.LUMINA_MANAGED_USER_DATA), 'library')
    : null;
  const sessionNonce = randomBytes(16).toString('hex');

  const requests = new Map();
  const seenNonces = new Set();
  const delivered = new Set();
  let rendererReady = false;
  let receiptQueue = Promise.resolve();
  let livenessPath = null;

  function trusted(event) {
    if (!isTrustedMainFrameSender(event, getWindow(), getTrustedUrl())) {
      throw new Error('Library bridge access denied');
    }
  }

  async function writeReceipt(entry) {
    if (!managed || !managedBridgeRoot) return;
    const receipt = Buffer.from(JSON.stringify({
      protocol: IMAGE_IMPORT_PROTOCOL,
      action: 'new-from-image',
      requestId: entry.requestId,
      state: entry.state,
      runtimeKey: currentRuntimeKey,
      instanceId: getInstanceId?.() || null,
      nonce: entry.nonce || null,
      workId: entry.workId || null,
      code: entry.code || null,
      error: entry.error || null,
      updatedAt: new Date().toISOString(),
    }));
    const receiptsDir = path.join(managedBridgeRoot, 'receipts');
    receiptQueue = receiptQueue.catch(() => {}).then(async () => {
      await fs.promises.mkdir(receiptsDir, { recursive: true });
      await atomicWrite(path.join(receiptsDir, `${entry.requestId}.json`), receipt);
    });
    await receiptQueue;
  }

  async function publishInstanceLiveness() {
    if (!managed || !managedBridgeRoot) return null;
    const instanceId = getInstanceId?.();
    if (!instanceId || !INSTANCE_ID_RE.test(instanceId)) return null;
    const instancesDir = path.join(managedBridgeRoot, 'instances');
    await fs.promises.mkdir(instancesDir, { recursive: true });
    const target = path.join(instancesDir, `${instanceId}.json`);
    const payload = Buffer.from(JSON.stringify({
      protocol: 1,
      pid: process.pid,
      startedAt: new Date().toISOString(),
      runtimeKey: currentRuntimeKey,
      instanceId,
      sessionNonce,
      capabilitiesVersion: 1,
      executablePath: process.execPath,
    }));
    await atomicWrite(target, payload);
    livenessPath = target;
    return target;
  }

  async function removeInstanceLiveness() {
    if (!livenessPath) return;
    const target = livenessPath;
    livenessPath = null;
    await fs.promises.rm(target, { force: true }).catch(() => {});
  }

  async function writePendingExternalRecord(payload) {
    const pendingDir = path.join(libraryRoot, 'pending');
    await fs.promises.mkdir(pendingDir, { recursive: true });
    const opId = payload.opId || randomUUID();
    const record = {
      protocol: 1,
      opId,
      ownership: 'external',
      via: payload.via,
      sourcePath: payload.externalPath,
      expectedSha256: payload.expectedSha256 || null,
      format: payload.formatHint || null,
      kind: payload.kind || null,
      title: payload.title || path.basename(payload.externalPath, path.extname(payload.externalPath)),
      mode: payload.mode || 'flat',
      workId: payload.workId || null,
      projectId: payload.projectId || null,
      revisionId: payload.revisionId || null,
      source: 'lumina',
      summary: payload.summary || {},
      createdAt: new Date().toISOString(),
    };
    await atomicWrite(
      path.join(pendingDir, `${opId}.json`),
      Buffer.from(JSON.stringify(record)),
    );
    return { status: 'pending', opId };
  }

  async function indexExternalSave(payload) {
    if (!payload || typeof payload.externalPath !== 'string' || !path.isAbsolute(payload.externalPath)) {
      return { status: 'skipped', reason: 'invalid_path' };
    }
    const normalized = path.normalize(payload.externalPath);
    if (isInsideDirectory(normalized, libraryRoot)) {
      return { status: 'skipped', reason: 'inside_library_root' };
    }
    const opId = payload.opId || randomUUID();
    const origin = getBackendOrigin?.();
    if (origin && typeof fetchImpl === 'function') {
      try {
        const res = await fetchImpl(`${origin}/api/library/deliveries/index-external`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...(librarySessionToken ? { 'X-Lumina-Library-Token': librarySessionToken } : {}),
          },
          body: JSON.stringify({
            external_path: normalized,
            via: payload.via,
            op_id: opId,
            title: payload.title,
            mode: payload.mode || 'flat',
            work_id: payload.workId,
            project_id: payload.projectId,
            revision_id: payload.revisionId,
            expected_sha256: payload.expectedSha256,
            format_hint: payload.formatHint,
            kind: payload.kind,
            summary: payload.summary,
          }),
        });
        if (res.ok) {
          const data = await res.json();
          return { status: 'indexed', opId, delivery: data.delivery || null };
        }
        if (res.status >= 400 && res.status < 500) {
          return { status: 'rejected', opId, httpStatus: res.status };
        }
      } catch (_) {
        // Fall through to crash-recoverable pending journal when backend is unavailable.
      }
    }
    return writePendingExternalRecord({ ...payload, externalPath: normalized, opId });
  }

  function deliverToRenderer(entry) {
    if (!rendererReady || !entry.payload || delivered.has(entry.requestId) || TERMINAL_STATES.has(entry.state)) {
      return;
    }
    delivered.add(entry.requestId);
    getWindow()?.webContents.send('library-image-import', {
      requestId: entry.requestId,
      mode: entry.mode,
      workId: entry.workId,
      nonce: entry.nonce,
      ...entry.payload,
    });
  }

  async function processImageImportRequest(input) {
    if (!input || typeof input.requestId !== 'string') return null;
    const requestId = input.requestId.trim();

    // Pure open-source standalone mode: zero-intrusion degradation when not managed by Launcher.
    if (!managed || !managedBridgeRoot) {
      return { requestId, state: 'ignored', code: 'standalone_mode' };
    }

    if (!REQUEST_ID_RE.test(requestId)) {
      return { requestId, state: 'failed', code: 'invalid_request_id' };
    }

    // Replay / idempotency guard: never create duplicate drafts
    const existing = requests.get(requestId);
    if (existing) {
      return {
        requestId: existing.requestId,
        state: existing.state,
        code: existing.code,
        error: existing.error,
        workId: existing.workId,
      };
    }

    const entry = {
      requestId,
      state: 'received',
      nonce: null,
      mode: null,
      workId: null,
      code: null,
      error: null,
      payload: null,
    };
    requests.set(requestId, entry);

    const fail = async (code, error) => {
      entry.state = 'failed';
      entry.code = code;
      entry.error = error;
      entry.payload = null;
      await writeReceipt(entry);
      return { requestId, state: 'failed', code, error };
    };

    // 1) Check CLI-level target instance flags first
    const cliTargetCheck = validateTargetInstance({
      targetRuntimeKey: input.targetRuntimeKey,
      targetInstanceId: input.targetInstanceId,
      currentRuntimeKey,
      currentInstanceId: getInstanceId?.(),
    });
    if (!cliTargetCheck.ok) {
      return fail(cliTargetCheck.code, cliTargetCheck.error);
    }

    await writeReceipt(entry);

    // 2) Read & validate controlled request file
    const requestsDir = path.join(managedBridgeRoot, 'requests');
    const requestFile = path.join(requestsDir, `${requestId}.json`);
    let rawRequest;
    try {
      const lstat = await fs.promises.lstat(requestFile);
      if (lstat.isSymbolicLink() || !lstat.isFile() || lstat.size > MAX_REQUEST_JSON_BYTES) {
        return fail('invalid_request_file', 'Request file is missing, symlinked, or oversized');
      }
      const realReqDir = await fs.promises.realpath(requestsDir);
      const realReqFile = await fs.promises.realpath(requestFile);
      if (!isInsideDirectory(realReqFile, realReqDir)) {
        return fail('invalid_request_file', 'Request file escapes controlled directory');
      }
      rawRequest = JSON.parse(await fs.promises.readFile(realReqFile, 'utf8'));
    } catch (err) {
      return fail('invalid_request_file', err.message || 'Unreadable request file');
    }

    if (
      !rawRequest ||
      rawRequest.protocol !== IMAGE_IMPORT_PROTOCOL ||
      rawRequest.action !== 'new-from-image' ||
      rawRequest.requestId !== requestId
    ) {
      return fail('invalid_request_schema', 'Request protocol, action, or requestId mismatch');
    }

    // 3) Target instance check from request JSON (authoritative)
    const reqTargetCheck = validateTargetInstance({
      targetRuntimeKey: rawRequest.targetRuntimeKey,
      targetInstanceId: rawRequest.targetInstanceId,
      currentRuntimeKey,
      currentInstanceId: getInstanceId?.(),
    });
    if (!reqTargetCheck.ok) {
      return fail(reqTargetCheck.code, reqTargetCheck.error);
    }

    // 4) Nonce & expiry check (anti-replay)
    if (typeof rawRequest.nonce !== 'string' || !NONCE_RE.test(rawRequest.nonce)) {
      return fail('invalid_nonce', 'Missing or malformed request nonce');
    }
    if (seenNonces.has(rawRequest.nonce)) {
      return fail('replayed_nonce', 'Request nonce has already been consumed');
    }
    seenNonces.add(rawRequest.nonce);
    entry.nonce = rawRequest.nonce;

    if (typeof rawRequest.expiresAt === 'string') {
      const expiresMs = Date.parse(rawRequest.expiresAt);
      if (!Number.isFinite(expiresMs) || Date.now() > expiresMs) {
        return fail('request_expired', 'Image import request has expired');
      }
    }

    // 5) Mode & source validation
    const mode = typeof rawRequest.mode === 'string' ? rawRequest.mode : 'flat';
    const allowedFormats = Object.hasOwn(SUPPORTED_IMAGE_IMPORT_MODES, mode)
      ? SUPPORTED_IMAGE_IMPORT_MODES[mode]
      : null;
    if (!allowedFormats) {
      return fail('unsupported_mode', `Unsupported image import mode: ${mode}`);
    }
    entry.mode = mode;
    entry.workId = typeof rawRequest.workId === 'string' && rawRequest.workId.trim()
      ? rawRequest.workId.trim()
      : randomUUID();

    const sourcePath = rawRequest.source?.path;
    const expectedSha256 = rawRequest.expectedSha256;
    if (expectedSha256 !== undefined && expectedSha256 !== null && !SHA256_RE.test(String(expectedSha256))) {
      return fail('invalid_digest', 'Malformed expectedSha256');
    }

    // 6) Single-handle read & verify image bytes (zero TOCTOU)
    try {
      entry.payload = await readVerifiedImageFile(sourcePath, expectedSha256, allowedFormats);
    } catch (err) {
      return fail('source_verification_failed', err.message || 'Image verification failed');
    }

    entry.state = rendererReady ? 'opening' : 'awaiting-user';
    await writeReceipt(entry);
    if (rendererReady) {
      deliverToRenderer(entry);
    }
    return { requestId: entry.requestId, state: entry.state, workId: entry.workId };
  }

  function enqueueArgv(argv) {
    const parsed = parseImageImportFromArgv(argv);
    if (!parsed) return null;
    return processImageImportRequest(parsed);
  }

  if (ipcMain && typeof ipcMain.handle === 'function') {
    ipcMain.handle('library-bridge-ready', (event) => {
      trusted(event);
      rendererReady = true;
      for (const entry of requests.values()) {
        if (!TERMINAL_STATES.has(entry.state) && entry.payload && !delivered.has(entry.requestId)) {
          entry.state = 'opening';
          void writeReceipt(entry);
          deliverToRenderer(entry);
        }
      }
      return { managed, libraryRoot };
    });

    ipcMain.handle('library-image-import-progress', async (event, requestId, state) => {
      trusted(event);
      const entry = requests.get(requestId);
      if (!entry || TERMINAL_STATES.has(entry.state)) return false;
      if (state !== 'awaiting-user' && state !== 'opening') {
        throw new Error('Invalid image import progress state');
      }
      entry.state = state;
      await writeReceipt(entry);
      return true;
    });

    ipcMain.handle('library-image-import-complete', async (event, requestId, state, detail = {}) => {
      trusted(event);
      const entry = requests.get(requestId);
      if (!entry || TERMINAL_STATES.has(entry.state)) return false;
      if (!TERMINAL_STATES.has(state)) {
        throw new Error('Invalid image import completion state');
      }
      entry.state = state;
      entry.code = detail?.code ? String(detail.code) : null;
      entry.error = detail?.error ? String(detail.error) : null;
      if (typeof detail?.workId === 'string' && detail.workId.trim()) {
        entry.workId = detail.workId.trim();
      }
      entry.payload = null;
      await writeReceipt(entry);
      return true;
    });
  }

  return {
    managed,
    libraryRoot,
    sessionNonce,
    publishInstanceLiveness,
    removeInstanceLiveness,
    indexExternalSave,
    processImageImportRequest,
    enqueueArgv,
    flushReceipts: () => receiptQueue,
  };
}

module.exports = {
  IMAGE_IMPORT_PROTOCOL,
  LIBRARY_SCHEMA_VERSION,
  MAX_IMPORT_IMAGE_BYTES,
  SUPPORTED_IMAGE_IMPORT_MODES,
  createLauncherBridgeHost,
  createLibrarySessionToken,
  detectImageFormatFromBytes,
  isManagedRuntimeEnv,
  parseImageImportFromArgv,
  readFlagValue,
  resolveLibraryRoot,
  validateTargetInstance,
};
