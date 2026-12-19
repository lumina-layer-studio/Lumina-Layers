const fs = require('node:fs');
const path = require('node:path');
const { createHash, randomBytes, randomUUID } = require('node:crypto');
const { isTrustedMainFrameSender } = require('./generated-file-directory.cjs');
const {
  ensureSafeDirectory,
  isRelativeInside,
  safeAtomicWrite,
  safeClaimExclusiveFile,
  safeReadJsonSingleFd,
  safeReadJsonSingleFdSync,
  safeRemoveFile,
  safeRemoveFileSync,
} = require('./safe-fs.cjs');
const {
  UUID_RE,
  isManagedRuntimeEnv,
  validateRuntimeKey,
  validateUuid,
} = require('./project-protocol.cjs');

const LIBRARY_SCHEMA_VERSION = 1;
const IMAGE_IMPORT_PROTOCOL = 1;
const MAX_REQUEST_JSON_BYTES = 64 * 1024;
const MAX_IMPORT_IMAGE_BYTES = 64 * 1024 * 1024;
const MAX_PENDING_IMAGE_REQUESTS = 4;
const MAX_TOTAL_QUEUED_BYTES = 128 * 1024 * 1024;
const INDEX_EXTERNAL_TIMEOUT_MS = 5000;
const HEAD_IDENTITY_SAMPLE_BYTES = 64 * 1024;

function isCompleteSourceIdentity(identity) {
  if (!identity || typeof identity !== 'object') return false;
  if (typeof identity.size !== 'number' || !Number.isInteger(identity.size) || identity.size < 0) return false;
  if (typeof identity.headSampleBytes !== 'number' || !Number.isInteger(identity.headSampleBytes)) return false;
  if (identity.headSampleBytes !== Math.min(identity.size, HEAD_IDENTITY_SAMPLE_BYTES)) return false;
  if (typeof identity.headSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(identity.headSha256)) return false;
  if (identity.dev === undefined || identity.dev === null || String(identity.dev).trim() === '') return false;
  if (identity.ino === undefined || identity.ino === null || String(identity.ino).trim() === '') return false;
  if (identity.mtimeNs === undefined || identity.mtimeNs === null || String(identity.mtimeNs).trim() === '') return false;
  return true;
}

function captureSourceFileIdentitySync(filePath) {
  if (typeof filePath !== 'string' || !filePath) return null;
  let fd = null;
  try {
    const flags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0);
    fd = fs.openSync(filePath, flags);
    const st = fs.fstatSync(fd, { bigint: true });
    if (!st.isFile()) return null;
    const size = Number(st.size);
    const sampleLen = Math.min(size, HEAD_IDENTITY_SAMPLE_BYTES);
    let headSha256 = null;
    if (sampleLen > 0) {
      const buf = Buffer.allocUnsafe(sampleLen);
      let offset = 0;
      while (offset < sampleLen) {
        const bytesRead = fs.readSync(fd, buf, offset, sampleLen - offset, offset);
        if (bytesRead <= 0) break;
        offset += bytesRead;
      }
      if (offset !== sampleLen) {
        return null;
      }
      headSha256 = createHash('sha256').update(buf.subarray(0, offset)).digest('hex');
    } else {
      headSha256 = createHash('sha256').update(Buffer.alloc(0)).digest('hex');
    }
    const postSt = fs.fstatSync(fd, { bigint: true });
    if (
      !postSt.isFile() ||
      postSt.dev !== st.dev ||
      postSt.ino !== st.ino ||
      postSt.size !== st.size ||
      postSt.mtimeNs !== st.mtimeNs
    ) {
      return null;
    }
    return {
      size,
      mtimeNs: String(st.mtimeNs),
      mtimeMs: Number(st.mtimeMs),
      ino: String(st.ino),
      dev: String(st.dev),
      headSha256,
      headSampleBytes: sampleLen,
    };
  } catch (_) {
    return null;
  } finally {
    if (fd !== null) {
      try { fs.closeSync(fd); } catch (_) {}
    }
  }
}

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

function isLibraryDisabled(env = process.env) {
  const raw = String(env?.LUMINA_LIBRARY_DISABLED || '').trim().toLowerCase();
  return raw === '1' || raw === 'true' || raw === 'yes' || raw === 'on';
}

function resolveLibraryMode(env = process.env) {
  if (isLibraryDisabled(env)) return 'disabled';
  if (isManagedRuntimeEnv(env)) return 'managed';
  return 'standalone';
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

function readFlagValue(argv, flag) {
  if (!Array.isArray(argv)) return undefined;
  const idx = argv.indexOf(flag);
  if (idx < 0 || typeof argv[idx + 1] !== 'string') return undefined;
  const val = argv[idx + 1].trim();
  return val || undefined;
}

function parseImageImportFromArgv(argv) {
  if (!Array.isArray(argv)) return null;
  const idx = argv.indexOf('--new-from-image');
  if (idx < 0 || typeof argv[idx + 1] !== 'string') return null;
  const requestId = argv[idx + 1].trim();
  if (!requestId) return null;
  const targetRuntimeKey = readFlagValue(argv, '--target-runtime-key');
  const targetInstanceId = readFlagValue(argv, '--target-instance-id');
  const sessionNonce = readFlagValue(argv, '--session-nonce');
  return {
    requestId,
    ...(targetRuntimeKey ? { targetRuntimeKey } : {}),
    ...(targetInstanceId ? { targetInstanceId } : {}),
    ...(sessionNonce ? { sessionNonce } : {}),
  };
}

function validateTargetInstance({
  targetRuntimeKey,
  targetInstanceId,
  sessionNonce,
  currentRuntimeKey,
  currentInstanceId,
  currentSessionNonce,
  requireRuntimeKey = true,
  requireInstanceId = false,
  requireSessionNonce = false,
}) {
  const hasRuntime = typeof targetRuntimeKey === 'string' && targetRuntimeKey.trim() !== '';
  if (requireRuntimeKey && !hasRuntime) {
    return {
      ok: false,
      code: 'target_instance_mismatch',
      error: 'Missing required targetRuntimeKey',
    };
  }
  if (hasRuntime) {
    if (!currentRuntimeKey || targetRuntimeKey.trim() !== currentRuntimeKey) {
      return {
        ok: false,
        code: 'target_instance_mismatch',
        error: `Target runtimeKey mismatch (expected ${targetRuntimeKey}, got ${currentRuntimeKey || 'standalone'})`,
      };
    }
  }

  const hasInstance = typeof targetInstanceId === 'string' && targetInstanceId.trim() !== '';
  if (requireInstanceId && !hasInstance) {
    return {
      ok: false,
      code: 'target_instance_mismatch',
      error: 'Missing required targetInstanceId for running-instance forward',
    };
  }
  if (hasInstance) {
    if (!currentInstanceId || targetInstanceId.trim() !== currentInstanceId) {
      return {
        ok: false,
        code: 'target_instance_mismatch',
        error: `Target instanceId mismatch (expected ${targetInstanceId}, got ${currentInstanceId || 'none'})`,
      };
    }
  }

  const hasSessionNonce = typeof sessionNonce === 'string' && sessionNonce.trim() !== '';
  if (requireSessionNonce && !hasSessionNonce) {
    return {
      ok: false,
      code: 'target_instance_mismatch',
      error: 'Missing required sessionNonce for running-instance forward',
    };
  }
  if (hasSessionNonce) {
    if (!currentSessionNonce || sessionNonce.trim() !== currentSessionNonce) {
      return {
        ok: false,
        code: 'target_instance_mismatch',
        error: 'Target sessionNonce mismatch',
      };
    }
  }

  return { ok: true };
}

function detectImageFormatFromBytes(bytes, filename = '') {
  if (!(bytes instanceof Uint8Array) || bytes.byteLength < 8) return null;
  if (
    bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47 &&
    bytes[4] === 0x0d && bytes[5] === 0x0a && bytes[6] === 0x1a && bytes[7] === 0x0a
  ) {
    return { format: 'png', mimeType: 'image/png' };
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return { format: 'jpeg', mimeType: 'image/jpeg' };
  }
  if (
    bytes.byteLength >= 12 &&
    bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46 &&
    bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50
  ) {
    return { format: 'webp', mimeType: 'image/webp' };
  }
  if (/\.svg$/i.test(filename)) {
    const decoder = new TextDecoder('utf-8', { fatal: false });
    const prefix = decoder.decode(bytes.subarray(0, 1024)).replace(/^\s*(?:<\?xml\s+[^?]*\?>\s*)?/, '');
    if (/^<svg(?=[\s/>])/i.test(prefix)) {
      return { format: 'svg', mimeType: 'image/svg+xml' };
    }
  }
  return null;
}

function safeRealpathSync(target) {
  const abs = path.resolve(target);
  try {
    return fs.realpathSync(abs);
  } catch (_) {
    // Walk up to the deepest existing ancestor so symlinks like /tmp -> /private/tmp
    // or symlinked parent folders are always resolved for not-yet-created targets.
    const suffix = [];
    let current = abs;
    while (true) {
      const parent = path.dirname(current);
      if (parent === current) return abs;
      suffix.unshift(path.basename(current));
      current = parent;
      try {
        const realAncestor = fs.realpathSync(current);
        return path.join(realAncestor, ...suffix);
      } catch (_err) {
        // Keep walking up
      }
    }
  }
}

function isInsideDirectory(candidate, root) {
  if (!candidate || !root) return false;
  const resolvedRoot = safeRealpathSync(root);
  const absCand = path.resolve(candidate);
  const resolvedCand = safeRealpathSync(absCand);
  const relResolved = path.relative(resolvedRoot, resolvedCand);
  if (isRelativeInside(relResolved)) {
    return true;
  }
  // Also resolve parent directory to catch non-existent files inside symlinked parent
  const resolvedParent = safeRealpathSync(path.dirname(absCand));
  const candViaParent = path.join(resolvedParent, path.basename(absCand));
  const relViaParent = path.relative(resolvedRoot, candViaParent);
  return isRelativeInside(relViaParent);
}

function isForbiddenUserSaveTarget(targetPath, { libraryRoot, forbiddenDirs = [] } = {}) {
  if (typeof targetPath !== 'string' || !path.isAbsolute(targetPath) || targetPath.includes('\0')) {
    return true;
  }
  const roots = [libraryRoot, ...forbiddenDirs].filter(Boolean);
  for (const root of roots) {
    if (isInsideDirectory(targetPath, root)) {
      return true;
    }
  }
  return false;
}

async function readControlledJsonSingleFd(
  dirPath,
  filename,
  maxBytes = MAX_REQUEST_JSON_BYTES,
  { trustedRoot = null, dirIdentities = null, env = process.env } = {},
) {
  const root = trustedRoot || path.dirname(dirPath);
  return safeReadJsonSingleFd(dirPath, filename, {
    trustedRoot: root,
    dirIdentities,
    maxBytes,
    env,
  });
}

async function readVerifiedImageFile(
  sourcePath,
  expectedSha256,
  allowedFormats,
  { authorizedRoot = null, allowedImageRoots = null, onReserveBytes = null } = {},
) {
  if (typeof sourcePath !== 'string' || !path.isAbsolute(sourcePath) || sourcePath.includes('\0')) {
    throw new Error('Image source path must be an absolute local path');
  }
  if (!expectedSha256 || !SHA256_RE.test(String(expectedSha256))) {
    throw new Error('Image source expectedSha256 is required');
  }
  const realSource = await fs.promises.realpath(sourcePath);
  const hasAllowedRoots = Array.isArray(allowedImageRoots) && allowedImageRoots.length > 0;
  if (!hasAllowedRoots && !authorizedRoot) {
    throw new Error('Image import requires authorizedRoot or host-configured allowedImageRoots');
  }
  if (hasAllowedRoots) {
    let withinAllowed = false;
    for (const root of allowedImageRoots) {
      if (typeof root !== 'string' || !path.isAbsolute(root)) continue;
      try {
        const realAllowed = await fs.promises.realpath(root);
        if (isInsideDirectory(realSource, realAllowed)) {
          withinAllowed = true;
          break;
        }
      } catch (_) {
        // Ignore non-existent configured root
      }
    }
    if (!withinAllowed) {
      throw new Error('Image source escapes host-configured authorized roots');
    }
  }
  if (authorizedRoot) {
    if (typeof authorizedRoot !== 'string' || !path.isAbsolute(authorizedRoot)) {
      throw new Error('Invalid authorizedRoot');
    }
    const realAuth = await fs.promises.realpath(authorizedRoot);
    if (!isInsideDirectory(realSource, realAuth)) {
      throw new Error('Image source escapes authorized root');
    }
  }
  const flags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0);
  const handle = await fs.promises.open(sourcePath, flags);
  try {
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size <= 0 || stat.size > MAX_IMPORT_IMAGE_BYTES) {
      throw new Error('Image source file is missing, empty, or exceeds size limit');
    }
    if (typeof onReserveBytes === 'function') {
      // Synchronously reserve exact byte budget BEFORE allocating buffer (prevents concurrent >128 MiB oversubscription)
      onReserveBytes(stat.size);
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
    if (sha256.toLowerCase() !== expectedSha256.toLowerCase()) {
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

function readLibraryIdSync(libraryRoot, { dirIdentities = null, env = process.env } = {}) {
  try {
    const raw = safeReadJsonSingleFdSync(libraryRoot, 'library.json', {
      trustedRoot: libraryRoot,
      dirIdentities,
      maxBytes: MAX_REQUEST_JSON_BYTES,
      env,
    });
    if (raw && typeof raw.libraryId === 'string' && UUID_RE.test(raw.libraryId)) {
      return raw.libraryId.toLowerCase();
    }
  } catch (_) {
    // library.json may not exist yet before backend initializes, or boundary check failed
  }
  return null;
}

function createLauncherBridgeHost({
  app,
  ipcMain,
  getWindow,
  getTrustedUrl,
  getBackendOrigin,
  getInstanceId,
  librarySessionToken,
  forbiddenSaveDirs = [],
  allowedImageRoots = null,
  fetchImpl = globalThis.fetch,
  env = process.env,
}) {
  const mode = resolveLibraryMode(env);
  const disabled = mode === 'disabled';
  const managed = mode === 'managed';
  const currentRuntimeKey = managed ? validateRuntimeKey(env.LUMINA_MANAGED_RUNTIME_KEY) : null;
  const libraryRoot = resolveLibraryRoot({ app, env });
  const managedBridgeRoot = managed
    ? path.join(path.normalize(env.LUMINA_MANAGED_USER_DATA), 'library')
    : null;
  const sessionNonce = randomBytes(16).toString('hex');
  const startedAt = new Date().toISOString();

  const MAX_TERMINAL_CACHE = 128;
  const bridgeDirIdentities = new Map();
  const libraryDirIdentities = new Map();
  const requests = new Map();
  const delivered = new Set();
  const pendingWrites = new Set();
  const urgentFlushers = new Map();
  const recentWriteFailures = new Map();
  let reservedBytes = 0;
  let expiryTimer = null;
  let rendererReady = false;
  let trackedContents = null;
  let receiptQueue = Promise.resolve();
  let pendingReceiptCount = 0;
  let livenessPath = null;
  let livenessPublishFailed = false;

  function watchRenderer() {
    const contents = getWindow()?.webContents;
    if (!contents || trackedContents === contents) return;
    trackedContents = contents;
    const reset = () => {
      rendererReady = false;
      delivered.clear();
    };
    contents.on?.('did-navigate', reset);
    contents.on?.('render-process-gone', reset);
    contents.on?.('destroyed', reset);
  }

  function trusted(event) {
    if (!isTrustedMainFrameSender(event, getWindow(), getTrustedUrl())) {
      throw new Error('Library bridge access denied');
    }
  }

  function isForbiddenSaveTarget(targetPath) {
    return isForbiddenUserSaveTarget(targetPath, {
      libraryRoot,
      forbiddenDirs: forbiddenSaveDirs,
    });
  }

  function releaseEntryBytes(entry) {
    if (entry && entry.reservedBytes > 0) {
      reservedBytes = Math.max(0, reservedBytes - entry.reservedBytes);
      entry.reservedBytes = 0;
    }
  }

  function evictOldTerminalEntries() {
    let terminalCount = 0;
    for (const entry of requests.values()) {
      if (TERMINAL_STATES.has(entry.state)) terminalCount += 1;
    }
    if (terminalCount <= MAX_TERMINAL_CACHE) return;
    for (const [id, entry] of requests.entries()) {
      if (terminalCount <= MAX_TERMINAL_CACHE) break;
      if (TERMINAL_STATES.has(entry.state)) {
        requests.delete(id);
        delivered.delete(id);
        terminalCount -= 1;
      }
    }
  }

  function scheduleExpiryTimer() {
    if (expiryTimer) {
      clearTimeout(expiryTimer);
      expiryTimer = null;
    }
    let earliestMs = Infinity;
    for (const entry of requests.values()) {
      if (!TERMINAL_STATES.has(entry.state) && entry.expiresMs && entry.expiresMs < earliestMs) {
        earliestMs = entry.expiresMs;
      }
    }
    if (!Number.isFinite(earliestMs)) return;
    const delayMs = Math.max(25, Math.min(earliestMs - Date.now() + 25, 60_000));
    expiryTimer = setTimeout(() => {
      expiryTimer = null;
      pruneExpiredQueuedRequests();
    }, delayMs);
    expiryTimer.unref?.();
  }

  function pruneExpiredQueuedRequests() {
    const now = Date.now();
    for (const [, entry] of requests.entries()) {
      if (TERMINAL_STATES.has(entry.state)) continue;
      if (entry.expiresMs && now > entry.expiresMs) {
        entry.state = 'failed';
        entry.code = 'request_expired';
        entry.error = 'Queued image import request expired before delivery';
        entry.payload = null;
        // New P2: Do NOT release reserved bytes while an in-flight read buffer is still live;
        // processImageImportRequest releases the reservation as soon as the read settles.
        if (!entry.reading) {
          releaseEntryBytes(entry);
        }
        void writeReceipt(entry).catch(() => {});
      }
    }
    evictOldTerminalEntries();
    scheduleExpiryTimer();
  }

  function currentQueueStats() {
    let activeCount = 0;
    for (const entry of requests.values()) {
      if (!TERMINAL_STATES.has(entry.state)) {
        activeCount += 1;
      }
    }
    return { activeCount, totalBytes: reservedBytes };
  }

  async function writeReceipt(entry) {
    if (!managed || !managedBridgeRoot || disabled) return;
    const safeId = validateUuid(entry.requestId, 'requestId');
    const receipt = Buffer.from(JSON.stringify({
      protocol: IMAGE_IMPORT_PROTOCOL,
      action: 'new-from-image',
      requestId: safeId,
      state: entry.state,
      runtimeKey: currentRuntimeKey,
      instanceId: getInstanceId?.() || null,
      pid: process.pid,
      libraryId: readLibraryIdSync(libraryRoot, { dirIdentities: libraryDirIdentities, env }),
      nonce: entry.nonce || null,
      workId: entry.workId || null,
      code: entry.code || null,
      error: entry.error || null,
      updatedAt: new Date().toISOString(),
    }));
    const receiptsDir = path.join(managedBridgeRoot, 'receipts');
    pendingReceiptCount += 1;
    const queued = receiptQueue.catch(() => {}).then(async () => {
      try {
        await safeAtomicWrite(path.join(receiptsDir, `${safeId}.json`), receipt, {
          trustedRoot: managedBridgeRoot,
          dirIdentities: bridgeDirIdentities,
          env,
        });
      } finally {
        pendingReceiptCount = Math.max(0, pendingReceiptCount - 1);
      }
    });
    receiptQueue = queued;
    await queued;
  }

  async function readExistingReceipt(requestId) {
    if (!managedBridgeRoot) return null;
    try {
      const safeId = validateUuid(requestId, 'requestId');
      const parsed = await safeReadJsonSingleFd(
        path.join(managedBridgeRoot, 'receipts'),
        `${safeId}.json`,
        {
          trustedRoot: managedBridgeRoot,
          dirIdentities: bridgeDirIdentities,
          maxBytes: MAX_REQUEST_JSON_BYTES,
          env,
        },
      );
      return parsed && typeof parsed === 'object' ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  async function claimPersistentToken(subdir, filename) {
    const dir = path.join(managedBridgeRoot, subdir);
    const bytes = Buffer.from(JSON.stringify({
      pid: process.pid,
      instanceId: getInstanceId?.() || null,
      claimedAt: new Date().toISOString(),
    }));
    return safeClaimExclusiveFile(dir, filename, bytes, {
      trustedRoot: managedBridgeRoot,
      dirIdentities: bridgeDirIdentities,
      env,
    });
  }

  async function checkInstanceLiveness(instanceId, { fallbackPid = null, requestId = null } = {}) {
    if (!managedBridgeRoot || typeof instanceId !== 'string' || !INSTANCE_ID_RE.test(instanceId)) {
      return 'unknown';
    }
    const probePid = (pid) => {
      if (!Number.isInteger(pid) || pid <= 0) return 'unknown';
      try {
        process.kill(pid, 0);
        return 'alive';
      } catch (killErr) {
        if (killErr && killErr.code === 'ESRCH') return 'dead';
        if (killErr && killErr.code === 'EPERM') return 'alive';
        return 'unknown';
      }
    };
    try {
      const info = await safeReadJsonSingleFd(
        path.join(managedBridgeRoot, 'instances'),
        `${instanceId}.json`,
        {
          trustedRoot: managedBridgeRoot,
          dirIdentities: bridgeDirIdentities,
          maxBytes: MAX_REQUEST_JSON_BYTES,
          env,
        },
      );
      if (!info || !Number.isInteger(info.pid) || info.pid <= 0) {
        return 'unknown';
      }
      return probePid(info.pid);
    } catch (_) {
      // P1-6: Missing or unreadable liveness file MUST NOT be treated as provably dead!
      // Check known PID from receipt or claim lock; if still alive -> 'alive', otherwise 'unknown'.
      if (Number.isInteger(fallbackPid) && fallbackPid > 0) {
        const res = probePid(fallbackPid);
        if (res === 'alive') return 'alive';
      }
      if (requestId) {
        try {
          const claimInfo = await safeReadJsonSingleFd(
            path.join(managedBridgeRoot, 'claims'),
            `${requestId}.lock`,
            {
              trustedRoot: managedBridgeRoot,
              dirIdentities: bridgeDirIdentities,
              maxBytes: MAX_REQUEST_JSON_BYTES,
              env,
            },
          );
          if (claimInfo && Number.isInteger(claimInfo.pid) && claimInfo.pid > 0) {
            const res = probePid(claimInfo.pid);
            if (res === 'alive') return 'alive';
          }
        } catch (_) {
          // Ignore claim read errors and stay conservatively 'unknown'
        }
      }
      return 'unknown';
    }
  }

  async function publishInstanceLiveness() {
    if (!managed || !managedBridgeRoot || disabled) return null;
    const instanceId = getInstanceId?.();
    if (!instanceId || !INSTANCE_ID_RE.test(instanceId)) {
      livenessPublishFailed = true;
      throw new Error('Cannot publish instance liveness without a valid instanceId');
    }
    const instancesDir = path.join(managedBridgeRoot, 'instances');
    const target = path.join(instancesDir, `${instanceId}.json`);
    const payload = Buffer.from(JSON.stringify({
      protocol: 1,
      pid: process.pid,
      startedAt,
      runtimeKey: currentRuntimeKey,
      instanceId,
      libraryId: readLibraryIdSync(libraryRoot, { dirIdentities: libraryDirIdentities, env }),
      sessionNonce,
      capabilitiesVersion: 1,
      executablePath: process.execPath,
    }));
    try {
      await safeAtomicWrite(target, payload, {
        trustedRoot: managedBridgeRoot,
        dirIdentities: bridgeDirIdentities,
        env,
      });
      livenessPath = target;
      livenessPublishFailed = false;
      return target;
    } catch (err) {
      livenessPublishFailed = true;
      throw err;
    }
  }

  async function removeInstanceLiveness() {
    if (!livenessPath) return;
    const target = livenessPath;
    livenessPath = null;
    await safeRemoveFile(target, {
      trustedRoot: managedBridgeRoot,
      dirIdentities: bridgeDirIdentities,
      env,
    }).catch(() => {});
  }

  function removeInstanceLivenessSync() {
    if (!livenessPath) return;
    const target = livenessPath;
    livenessPath = null;
    safeRemoveFileSync(target, {
      trustedRoot: managedBridgeRoot,
      dirIdentities: bridgeDirIdentities,
      env,
    });
  }

  async function writePendingExternalRecord(payload) {
    if (disabled) {
      return { status: 'disabled' };
    }
    const pendingDir = path.join(libraryRoot, 'pending');
    const opId = payload.opId ? validateUuid(payload.opId, 'opId') : randomUUID();
    const rawSourceIdentity =
      payload.sourceIdentity ||
      (!payload.expectedSha256 ? captureSourceFileIdentitySync(payload.externalPath) : null);
    const sourceIdentity = isCompleteSourceIdentity(rawSourceIdentity) ? rawSourceIdentity : null;
    const record = {
      protocol: 1,
      opId,
      ownership: 'external',
      via: payload.via,
      sourcePath: payload.externalPath,
      expectedSha256: payload.expectedSha256 || null,
      ...(sourceIdentity ? { sourceIdentity } : {}),
      format: payload.formatHint || null,
      kind: payload.kind || null,
      title: payload.title || path.basename(payload.externalPath, path.extname(payload.externalPath)),
      mode: payload.mode || '',
      workId: payload.workId || null,
      projectId: payload.projectId || null,
      revisionId: payload.revisionId || null,
      source: 'lumina',
      summary: payload.summary || {},
      createdAt: new Date().toISOString(),
    };
    // P0-1: Bind libraryRoot -> pending directory identity; refuse symlinks/junctions immediately!
    // P0-2: Use .ext-<opId>.json.<uuid>.tmp prefix so Python reconciler never misclassifies Electron temps.
    await safeAtomicWrite(
      path.join(pendingDir, `${opId}.json`),
      Buffer.from(JSON.stringify(record)),
      {
        trustedRoot: libraryRoot,
        dirIdentities: libraryDirIdentities,
        tempPrefix: `ext-${opId}.json`,
        allowOverwrite: false,
        env,
      },
    );
    return { status: 'pending', opId };
  }

  async function indexExternalSave(payload) {
    if (disabled) {
      return { status: 'disabled' };
    }
    if (!payload || typeof payload.externalPath !== 'string' || !path.isAbsolute(payload.externalPath)) {
      return { status: 'skipped', reason: 'invalid_path' };
    }
    const normalized = path.normalize(payload.externalPath);
    if (isForbiddenSaveTarget(normalized)) {
      return { status: 'skipped', reason: 'forbidden_target' };
    }

    let opId;
    try {
      opId = payload.opId ? validateUuid(payload.opId, 'opId') : randomUUID();
    } catch (_) {
      return { status: 'skipped', reason: 'invalid_op_id' };
    }

    let urgentWritten = false;
    let pendingPersistPromise = null;
    const persistPendingRecord = () => {
      if (urgentWritten) {
        return Promise.resolve({ status: 'pending', opId });
      }
      if (!pendingPersistPromise) {
        pendingPersistPromise = Promise.resolve()
          .then(() => writePendingExternalRecord({ ...payload, externalPath: normalized, opId }))
          .then((result) => {
            urgentWritten = true;
            return result;
          })
          .catch((err) => {
            pendingPersistPromise = null;
            throw err;
          });
      }
      return pendingPersistPromise;
    };
    const urgentFlush = async () => {
      await persistPendingRecord();
    };

    const run = (async () => {
      const origin = getBackendOrigin?.();
      if (origin && typeof fetchImpl === 'function') {
        try {
          const signal = typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function'
            ? AbortSignal.timeout(INDEX_EXTERNAL_TIMEOUT_MS)
            : undefined;
          const res = await fetchImpl(`${origin}/api/library/deliveries/index-external`, {
            method: 'POST',
            signal,
            headers: {
              'Content-Type': 'application/json',
              ...(librarySessionToken ? { 'X-Lumina-Library-Token': librarySessionToken } : {}),
            },
            body: JSON.stringify({
              external_path: normalized,
              via: payload.via,
              op_id: opId,
              title: payload.title,
              mode: payload.mode,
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
          if (res.status === 503) {
            let errCode = null;
            try {
              const errBody = await res.json();
              errCode = errBody?.code || errBody?.detail?.code || null;
            } catch (_) {
              errCode = null;
            }
            if (errCode === 'library_corrupted') {
              return { status: 'corrupted', opId, httpStatus: 503, code: 'library_corrupted' };
            }
            return { status: 'disabled', opId, httpStatus: 503, code: errCode || 'library_disabled' };
          }
          if (res.status >= 400 && res.status < 500) {
            return { status: 'rejected', opId, httpStatus: res.status };
          }
        } catch (_) {
          // Backend unreachable or timed out -> write crash-recoverable pending journal
        }
      }
      return persistPendingRecord();
    })();

    pendingWrites.add(run);
    urgentFlushers.set(run, urgentFlush);
    try {
      return await run;
    } catch (reason) {
      const err = reason instanceof Error ? reason : new Error(String(reason));
      recentWriteFailures.set(run, err);
      throw err;
    } finally {
      pendingWrites.delete(run);
      urgentFlushers.delete(run);
    }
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

  async function processImageImportRequest(input, options = {}) {
    if (!input || typeof input.requestId !== 'string') return null;
    const isColdStart = Boolean(options.isColdStart);
    const rawRequestId = input.requestId.trim();

    if (disabled) {
      return { requestId: rawRequestId, state: 'ignored', code: 'library_disabled' };
    }
    if (!managed || !managedBridgeRoot) {
      return { requestId: rawRequestId, state: 'ignored', code: 'standalone_mode' };
    }

    let requestId;
    try {
      requestId = validateUuid(rawRequestId, 'requestId');
    } catch (_) {
      return { requestId: rawRequestId, state: 'failed', code: 'invalid_request_id' };
    }

    // 1) CLI-level target check BEFORE in-memory cache lookup or touching receipts
    // (wrong instance must NEVER receive cached state or clobber receipts!)
    const cliTargetCheck = validateTargetInstance({
      targetRuntimeKey: input.targetRuntimeKey,
      targetInstanceId: input.targetInstanceId,
      sessionNonce: input.sessionNonce,
      currentRuntimeKey,
      currentInstanceId: getInstanceId?.(),
      currentSessionNonce: sessionNonce,
      requireRuntimeKey: false,
      requireInstanceId: false,
      requireSessionNonce: false,
    });
    if (!cliTargetCheck.ok) {
      return { requestId, state: 'failed', code: cliTargetCheck.code, error: cliTargetCheck.error };
    }

    // In-memory idempotency check (only after target validation succeeds)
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

    // 2) Single-fd controlled read of requests/<requestId>.json
    const requestsDir = path.join(managedBridgeRoot, 'requests');
    let rawRequest;
    try {
      rawRequest = await readControlledJsonSingleFd(requestsDir, `${requestId}.json`, MAX_REQUEST_JSON_BYTES, {
        trustedRoot: managedBridgeRoot,
        dirIdentities: bridgeDirIdentities,
        env,
      });
    } catch (err) {
      return { requestId, state: 'failed', code: 'invalid_request_file', error: err.message || 'Unreadable request file' };
    }

    if (
      !rawRequest ||
      rawRequest.protocol !== IMAGE_IMPORT_PROTOCOL ||
      rawRequest.action !== 'new-from-image' ||
      String(rawRequest.requestId || '').toLowerCase() !== requestId
    ) {
      return { requestId, state: 'failed', code: 'invalid_request_schema', error: 'Request protocol, action, or requestId mismatch' };
    }

    // 3) Authoritative target runtimeKey / instanceId / sessionNonce / libraryId check
    // Wrong instance MUST NOT write to receipts/<requestId>.json!
    const reqTargetCheck = validateTargetInstance({
      targetRuntimeKey: rawRequest.targetRuntimeKey,
      targetInstanceId: rawRequest.targetInstanceId,
      sessionNonce: rawRequest.sessionNonce,
      currentRuntimeKey,
      currentInstanceId: getInstanceId?.(),
      currentSessionNonce: sessionNonce,
      requireRuntimeKey: true,
      requireInstanceId: !isColdStart,
      requireSessionNonce: !isColdStart,
    });
    if (!reqTargetCheck.ok) {
      return { requestId, state: 'failed', code: reqTargetCheck.code, error: reqTargetCheck.error };
    }

    const currentLibraryId = readLibraryIdSync(libraryRoot, { dirIdentities: libraryDirIdentities, env });
    const hasRequestLibraryId = rawRequest.libraryId !== undefined && rawRequest.libraryId !== null && rawRequest.libraryId !== '';
    if (hasRequestLibraryId) {
      if (!UUID_RE.test(String(rawRequest.libraryId))) {
        return { requestId, state: 'failed', code: 'target_instance_mismatch', error: 'Invalid target libraryId' };
      }
      if (!currentLibraryId) {
        return { requestId, state: 'failed', code: 'target_instance_mismatch', error: 'Current library identity is not initialized yet' };
      }
      if (String(rawRequest.libraryId).toLowerCase() !== currentLibraryId) {
        return { requestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target libraryId mismatch' };
      }
    } else if (!isColdStart) {
      return { requestId, state: 'failed', code: 'target_instance_mismatch', error: 'Missing required libraryId for running-instance forward' };
    }

    if (managed && livenessPublishFailed) {
      return {
        requestId,
        state: 'failed',
        code: 'instance_liveness_unavailable',
        error: 'Instance liveness publication failed; refusing to accept managed requests',
      };
    }

    // 4) Persistent one-time claim on requestId (survives restart; recovers crashed prior non-terminal claims)
    const claimedRequest = await claimPersistentToken('claims', `${requestId}.lock`);
    if (!claimedRequest) {
      const priorReceipt = await readExistingReceipt(requestId);
      if (priorReceipt) {
        const priorState = priorReceipt.state || 'failed';
        const priorIsTerminal = TERMINAL_STATES.has(priorState);
        const currentInst = getInstanceId?.() || null;
        const expiresMs = typeof rawRequest.expiresAt === 'string' ? Date.parse(rawRequest.expiresAt) : NaN;
        const isExpired = Number.isFinite(expiresMs) && Date.now() > expiresMs;
        if (!priorIsTerminal) {
          const differentPriorInstance = Boolean(
            priorReceipt.instanceId && currentInst && priorReceipt.instanceId !== currentInst,
          );
          const priorLiveness = differentPriorInstance
            ? await checkInstanceLiveness(priorReceipt.instanceId, {
              fallbackPid: priorReceipt.pid,
              requestId,
            })
            : 'alive';
          // P1-6: Only rewrite receipt to interrupted_prior_instance when prior instance is PROVABLY dead (ESRCH).
          // When liveness file is missing/unreadable ('unknown') or PID is alive ('alive'), preserve original receipt!
          if (isExpired || (differentPriorInstance && priorLiveness === 'dead')) {
            const terminalCode = isExpired ? 'request_expired' : 'interrupted_prior_instance';
            const terminalError = isExpired
              ? 'Prior claimed request expired before completion'
              : 'Prior Studio instance exited before completing this request; retry with a new requestId';
            const recoveredEntry = {
              requestId,
              state: 'failed',
              nonce: priorReceipt.nonce || rawRequest.nonce || null,
              workId: priorReceipt.workId || rawRequest.workId || null,
              code: terminalCode,
              error: terminalError,
            };
            await writeReceipt(recoveredEntry);
            return {
              requestId,
              state: 'failed',
              code: terminalCode,
              error: terminalError,
              workId: recoveredEntry.workId,
            };
          }
        }
        return {
          requestId,
          state: priorState,
          code: priorReceipt.code || 'already_claimed',
          error: priorReceipt.error || null,
          workId: priorReceipt.workId || null,
        };
      }
      return { requestId, state: 'failed', code: 'already_claimed', error: 'Request already claimed' };
    }

    const entry = {
      requestId,
      state: 'received',
      nonce: null,
      mode: null,
      workId: null,
      code: null,
      error: null,
      expiresMs: null,
      payload: null,
      reservedBytes: 0,
    };
    requests.set(requestId, entry);

    const fail = async (code, error) => {
      entry.state = 'failed';
      entry.code = code;
      entry.error = error;
      entry.payload = null;
      releaseEntryBytes(entry);
      evictOldTerminalEntries();
      scheduleExpiryTimer();
      await writeReceipt(entry);
      return { requestId, state: 'failed', code, error };
    };

    // 5) Nonce & persistent anti-replay check
    if (typeof rawRequest.nonce !== 'string' || !NONCE_RE.test(rawRequest.nonce)) {
      return fail('invalid_nonce', 'Missing or malformed request nonce');
    }
    entry.nonce = rawRequest.nonce;
    const nonceDigest = createHash('sha256').update(rawRequest.nonce).digest('hex');
    const claimedNonce = await claimPersistentToken('nonces', `${nonceDigest}.lock`);
    if (!claimedNonce) {
      return fail('replayed_nonce', 'Request nonce has already been consumed');
    }

    // 6) Mandatory expiresAt check
    if (typeof rawRequest.expiresAt !== 'string' || !rawRequest.expiresAt.trim()) {
      return fail('request_expired', 'Missing required expiresAt timestamp');
    }
    const expiresMs = Date.parse(rawRequest.expiresAt);
    if (!Number.isFinite(expiresMs) || Date.now() > expiresMs) {
      return fail('request_expired', 'Image import request has expired');
    }
    entry.expiresMs = expiresMs;

    // 7) Queue bounds check (prune expired first)
    pruneExpiredQueuedRequests();
    const { activeCount } = currentQueueStats();
    // Note: entry itself is already counted in requests Map as activeCount >= 1
    if (activeCount > MAX_PENDING_IMAGE_REQUESTS) {
      return fail('queue_full', 'Too many pending image import requests');
    }

    await writeReceipt(entry);

    // 8) Mode & workId validation
    const importMode = typeof rawRequest.mode === 'string' ? rawRequest.mode : 'flat';
    const allowedFormats = Object.hasOwn(SUPPORTED_IMAGE_IMPORT_MODES, importMode)
      ? SUPPORTED_IMAGE_IMPORT_MODES[importMode]
      : null;
    if (!allowedFormats) {
      return fail('unsupported_mode', `Unsupported image import mode: ${importMode}`);
    }
    entry.mode = importMode;
    if (typeof rawRequest.workId === 'string' && rawRequest.workId.trim()) {
      try {
        entry.workId = validateUuid(rawRequest.workId.trim(), 'workId');
      } catch (_) {
        return fail('invalid_request_schema', 'Malformed workId');
      }
    } else {
      entry.workId = randomUUID();
    }

    // 9) Mandatory expectedSha256 + single-handle image read with atomic 128 MiB reservation
    const sourcePath = rawRequest.source?.path;
    const expectedSha256 = rawRequest.expectedSha256;
    if (typeof expectedSha256 !== 'string' || !SHA256_RE.test(expectedSha256)) {
      return fail('invalid_digest', 'Missing or malformed expectedSha256');
    }

    let queueOverflow = false;
    entry.reading = true;
    scheduleExpiryTimer();
    let loadedPayload;
    try {
      loadedPayload = await readVerifiedImageFile(sourcePath, expectedSha256, allowedFormats, {
        authorizedRoot: rawRequest.authorizedRoot || null,
        allowedImageRoots,
        onReserveBytes: (byteLen) => {
          if (reservedBytes + byteLen > MAX_TOTAL_QUEUED_BYTES) {
            queueOverflow = true;
            throw new Error('Pending image import queue byte limit exceeded');
          }
          reservedBytes += byteLen;
          entry.reservedBytes = byteLen;
        },
      });
    } catch (err) {
      entry.reading = false;
      return fail(
        queueOverflow ? 'queue_full' : 'source_verification_failed',
        err.message || 'Image verification failed',
      );
    }
    entry.reading = false;

    // New P2: Re-check terminal/expired state after async read completes!
    // Never deliver or flip a request that expired while reading back to opening.
    if (TERMINAL_STATES.has(entry.state) || (entry.expiresMs && Date.now() > entry.expiresMs)) {
      const wasTerminal = TERMINAL_STATES.has(entry.state);
      entry.state = 'failed';
      entry.code = entry.code || 'request_expired';
      entry.error = entry.error || 'Queued image import request expired during read';
      entry.payload = null;
      releaseEntryBytes(entry);
      evictOldTerminalEntries();
      scheduleExpiryTimer();
      if (!wasTerminal) {
        await writeReceipt(entry);
      }
      return {
        requestId: entry.requestId,
        state: 'failed',
        code: entry.code,
        error: entry.error,
      };
    }

    entry.payload = loadedPayload;
    entry.state = rendererReady ? 'opening' : 'awaiting-user';
    scheduleExpiryTimer();
    await writeReceipt(entry);
    if (rendererReady) {
      deliverToRenderer(entry);
    }
    return { requestId: entry.requestId, state: entry.state, workId: entry.workId };
  }

  function enqueueArgv(argv, options = {}) {
    const parsed = parseImageImportFromArgv(argv);
    if (!parsed) return null;
    return processImageImportRequest(parsed, options);
  }

  if (ipcMain && typeof ipcMain.handle === 'function') {
    ipcMain.handle('library-bridge-ready', (event) => {
      trusted(event);
      watchRenderer();
      rendererReady = true;
      pruneExpiredQueuedRequests();
      for (const entry of requests.values()) {
        if (!TERMINAL_STATES.has(entry.state) && entry.payload && !delivered.has(entry.requestId)) {
          entry.state = 'opening';
          void writeReceipt(entry);
          deliverToRenderer(entry);
        }
      }
      return { managed, disabled, mode, libraryRoot };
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
      releaseEntryBytes(entry);
      evictOldTerminalEntries();
      scheduleExpiryTimer();
      await writeReceipt(entry);
      return true;
    });
  }

  return {
    mode,
    disabled,
    managed,
    libraryRoot,
    sessionNonce,
    startedAt,
    getLibraryId: () => readLibraryIdSync(libraryRoot, { dirIdentities: libraryDirIdentities, env }),
    hasPendingWrites: () => pendingWrites.size > 0 || recentWriteFailures.size > 0 || pendingReceiptCount > 0,
    trackPendingWrite: (promise, { onUrgentFlush } = {}) => {
      if (!promise || typeof promise.finally !== 'function') return promise;
      pendingWrites.add(promise);
      if (typeof onUrgentFlush === 'function') {
        urgentFlushers.set(promise, onUrgentFlush);
      }
      // Attach a handled rejection listener so fast-failing background jobs never trigger
      // UnhandledPromiseRejection, while still recording the failure for flushPendingWrites().
      promise.then(
        () => {
          pendingWrites.delete(promise);
          urgentFlushers.delete(promise);
        },
        (reason) => {
          const err = reason instanceof Error ? reason : new Error(String(reason));
          pendingWrites.delete(promise);
          urgentFlushers.delete(promise);
          recentWriteFailures.set(promise, err);
        },
      );
      return promise;
    },
    writePendingExternalRecord,
    isForbiddenSaveTarget,
    publishInstanceLiveness,
    removeInstanceLiveness,
    removeInstanceLivenessSync,
    indexExternalSave,
    processImageImportRequest,
    enqueueArgv,
    flushReceipts: () => receiptQueue,
    flushPendingWrites: async ({ timeoutMs = null, onError = null, extraFlushers = [] } = {}) => {
      const failures = [];
      const seenErrors = new Set();
      const recordFailure = (reason, prefix = 'Pending write flush failed:') => {
        const err = reason instanceof Error ? reason : new Error(String(reason));
        if (seenErrors.has(err)) return;
        seenErrors.add(err);
        failures.push(err);
        if (typeof onError === 'function') onError(err);
        else console.error('[launcher-bridge]', prefix, err.message);
      };
      const drainRecentFailures = () => {
        if (recentWriteFailures.size === 0) return;
        for (const err of recentWriteFailures.values()) {
          recordFailure(err, 'Pending write failed:');
        }
        recentWriteFailures.clear();
      };
      const raceWithTimeout = (promise, budgetMs) => {
        let timer = null;
        return Promise.race([
          promise.then((value) => ({ timedOut: false, value })),
          new Promise((resolve) => {
            timer = setTimeout(() => resolve({ timedOut: true, value: null }), Math.max(0, budgetMs));
          }),
        ]).finally(() => {
          if (timer !== null) clearTimeout(timer);
        });
      };
      drainRecentFailures();
      const normalizedExtraFlushers = Array.isArray(extraFlushers)
        ? extraFlushers
            .map((entry) => {
              if (typeof entry === 'function') {
                return { flush: entry, hasPending: null };
              }
              if (entry && typeof entry.flush === 'function') {
                return {
                  flush: entry.flush,
                  hasPending: typeof entry.hasPending === 'function' ? entry.hasPending : null,
                };
              }
              return null;
            })
            .filter(Boolean)
        : [];
      const callExtraFlusher = (entry) => {
        try {
          const raw = entry.flush();
          return { raw, promise: Promise.resolve(raw) };
        } catch (err) {
          return { raw: null, promise: Promise.reject(err) };
        }
      };
      const hasExtraPending = (prevRaws) =>
        normalizedExtraFlushers.some((entry, idx) => {
          if (entry.hasPending && entry.hasPending()) return true;
          try {
            return entry.flush() !== prevRaws[idx];
          } catch (_) {
            return false;
          }
        });

      let overallTimedOut = false;
      let ranUrgentFlush = false;
      const deadline = typeof timeoutMs === 'number' && timeoutMs > 0 ? Date.now() + timeoutMs : null;

      while (true) {
        if (pendingWrites.size > 0) {
          if (deadline !== null) {
            const remainingForWrites = Math.max(0, deadline - Date.now());
            const canRunUrgent = !ranUrgentFlush && urgentFlushers.size > 0;
            const writeBudget = canRunUrgent
              ? Math.min(
                  remainingForWrites,
                  Math.max(100, Math.min(timeoutMs - 1000, Math.floor(timeoutMs * 0.65))),
                )
              : remainingForWrites;
            const initialRace = await raceWithTimeout(Promise.allSettled([...pendingWrites]), writeBudget);
            const writeRaceTimedOut = Boolean(initialRace.timedOut);
            if (!writeRaceTimedOut && Array.isArray(initialRace.value)) {
              for (const outcome of initialRace.value) {
                if (outcome.status === 'rejected') {
                  recordFailure(outcome.reason);
                }
              }
            }
            if (writeRaceTimedOut && canRunUrgent) {
              ranUrgentFlush = true;
              const flushTasks = [...urgentFlushers.values()].map((fn) => Promise.resolve().then(() => fn()));
              const urgentBudget = Math.max(0, deadline - Date.now());
              const urgentRace = await raceWithTimeout(Promise.allSettled(flushTasks), urgentBudget);
              if (urgentRace.timedOut || !Array.isArray(urgentRace.value)) {
                overallTimedOut = true;
                recordFailure(new Error('Urgent pending write flush timed out before quit'), 'Urgent pending write flush timed out:');
                break;
              }
              for (const outcome of urgentRace.value) {
                if (outcome.status === 'rejected') {
                  recordFailure(outcome.reason, 'Urgent pending write flush failed:');
                }
              }
            } else if (writeRaceTimedOut) {
              overallTimedOut = true;
              recordFailure(new Error('Pending write flush timed out before quit'), 'Pending write flush timed out:');
              break;
            }
          } else {
            const settled = await Promise.allSettled([...pendingWrites]);
            for (const outcome of settled) {
              if (outcome.status === 'rejected') {
                recordFailure(outcome.reason);
              }
            }
          }
        }

        const snapshotReceiptQueue = receiptQueue;
        const extraSnapshots = normalizedExtraFlushers.map((entry) => callExtraFlusher(entry));
        const extraRawRefs = extraSnapshots.map((item) => item.raw);
        const receiptTasks = [
          snapshotReceiptQueue,
          ...extraSnapshots.map((item) => item.promise),
        ];

        if (deadline !== null) {
          const receiptBudget = Math.max(0, deadline - Date.now());
          const receiptRace = await raceWithTimeout(Promise.allSettled(receiptTasks), receiptBudget);
          if (receiptRace.timedOut || !Array.isArray(receiptRace.value)) {
            overallTimedOut = true;
            recordFailure(new Error('Receipt queue flush timed out before quit'), 'Receipt queue flush timed out:');
            break;
          }
          for (const outcome of receiptRace.value) {
            if (outcome.status === 'rejected') {
              recordFailure(outcome.reason, 'Receipt queue flush failed:');
            }
          }
        } else {
          const settledReceipts = await Promise.allSettled(receiptTasks);
          for (const outcome of settledReceipts) {
            if (outcome.status === 'rejected') {
              recordFailure(outcome.reason, 'Receipt queue flush failed:');
            }
          }
        }

        // Allow microtasks triggered by just-settled receipts/writes to enqueue follow-up receipts.
        await Promise.resolve();

        const stillHasWork =
          pendingWrites.size > 0 ||
          pendingReceiptCount > 0 ||
          receiptQueue !== snapshotReceiptQueue ||
          hasExtraPending(extraRawRefs);

        if (!stillHasWork) {
          break;
        }
        if (deadline !== null && Date.now() >= deadline) {
          overallTimedOut = true;
          recordFailure(new Error('Receipt queue flush timed out before quit'), 'Receipt queue flush timed out:');
          break;
        }
      }

      drainRecentFailures();
      const hasAnyPendingAtExit =
        pendingWrites.size > 0 ||
        pendingReceiptCount > 0 ||
        normalizedExtraFlushers.some((entry) => Boolean(entry.hasPending && entry.hasPending()));
      if (overallTimedOut && failures.length === 0) {
        recordFailure(new Error('Pending library write flush timed out before quit'), 'Pending library write flush timed out:');
      }
      return {
        ok: failures.length === 0 && !overallTimedOut && !hasAnyPendingAtExit,
        timedOut: overallTimedOut,
        failures,
      };
    },
  };
}

module.exports = {
  IMAGE_IMPORT_PROTOCOL,
  LIBRARY_SCHEMA_VERSION,
  MAX_IMPORT_IMAGE_BYTES,
  MAX_PENDING_IMAGE_REQUESTS,
  MAX_TOTAL_QUEUED_BYTES,
  SUPPORTED_IMAGE_IMPORT_MODES,
  captureSourceFileIdentitySync,
  createLauncherBridgeHost,
  createLibrarySessionToken,
  detectImageFormatFromBytes,
  isForbiddenUserSaveTarget,
  isLibraryDisabled,
  isManagedRuntimeEnv,
  parseImageImportFromArgv,
  readFlagValue,
  resolveLibraryMode,
  resolveLibraryRoot,
  validateTargetInstance,
};
