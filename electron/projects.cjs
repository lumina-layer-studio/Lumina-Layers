const fs = require('fs');
const path = require('path');
const { createHash, randomUUID } = require('crypto');
const {
  ProjectOpenBroker,
  MAX_PROJECT_BYTES,
  UUID_RE,
  isManagedRuntimeEnv,
  validateProjectPath,
  validateRequestId,
  validateUuid,
} = require('./project-protocol.cjs');
const { isTrustedMainFrameSender } = require('./generated-file-directory.cjs');
const {
  safeAtomicWrite,
  safeClaimExclusiveFile,
  safeReadJsonSingleFd,
  safeReadJsonSingleFdSync,
} = require('./safe-fs.cjs');

function projectOpenFromArgv(argv) {
  const index = argv.indexOf('--open-project');
  const projectPath = index >= 0
    ? argv[index + 1]
    : argv.find(arg => typeof arg === 'string' && path.isAbsolute(arg) && /\.lum$/i.test(arg));
  if (!projectPath) return null;
  const idIndex = argv.indexOf('--project-request-id');
  const requestId = idIndex >= 0 ? argv[idIndex + 1] : undefined;
  const rkIndex = argv.indexOf('--target-runtime-key');
  const targetRuntimeKey = rkIndex >= 0 ? argv[rkIndex + 1] : undefined;
  const iidIndex = argv.indexOf('--target-instance-id');
  const targetInstanceId = iidIndex >= 0 ? argv[iidIndex + 1] : undefined;
  const snIndex = argv.indexOf('--session-nonce');
  const sessionNonce = snIndex >= 0 ? argv[snIndex + 1] : undefined;
  const lidIndex = argv.indexOf('--library-id');
  const libraryId = lidIndex >= 0 ? argv[lidIndex + 1] : undefined;
  const widIndex = argv.indexOf('--work-id');
  const hasWorkIdArg = widIndex >= 0;
  const workId = hasWorkIdArg ? (argv[widIndex + 1] ?? '') : undefined;
  const nonceIndex = argv.indexOf('--project-nonce');
  const nonce = nonceIndex >= 0 ? argv[nonceIndex + 1] : undefined;
  return {
    projectPath,
    ...(requestId !== undefined ? { requestId } : {}),
    ...(targetRuntimeKey ? { targetRuntimeKey } : {}),
    ...(targetInstanceId ? { targetInstanceId } : {}),
    ...(sessionNonce ? { sessionNonce } : {}),
    ...(libraryId ? { libraryId } : {}),
    ...(hasWorkIdArg ? { workId } : {}),
    ...(nonce ? { nonce } : {}),
  };
}

async function atomicWrite(target, bytes, fileSystem = fs.promises) {
  const temporary = path.join(path.dirname(target), `.${path.basename(target)}.${randomUUID()}.tmp`);
  let handle;
  let created = false;
  try {
    handle = await fileSystem.open(temporary, 'wx', 0o600);
    created = true;
    await handle.writeFile(bytes);
    await handle.sync();
    await handle.close();
    handle = null;
    await fileSystem.rename(temporary, target);
  } finally {
    if (handle) await handle.close();
    if (created) await fileSystem.rm(temporary, { force: true });
  }
}

function projectDigest(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}

// Bound reads even if an external writer grows the file after the check.
async function readProjectDigest(target) {
  const hash = createHash('sha256');
  let length = 0;
  for await (const chunk of fs.createReadStream(target)) {
    length += chunk.length;
    if (length > MAX_PROJECT_BYTES) throw new Error('Project exceeds its size limit');
    hash.update(chunk);
  }
  return hash.digest('hex');
}

function createProjectsHost({
  app,
  ipcMain,
  dialog,
  dialogDirectories,
  getDefaultDirectory = () => undefined,
  shell,
  getWindow,
  getTrustedUrl,
  getInstanceId = null,
  getSessionNonce = null,
  getLibraryId = null,
  isForbiddenSaveTarget = null,
  onExternalSaved = null,
  env = process.env,
}) {
  const broker = new ProjectOpenBroker();
  const projectDirIdentities = new Map();
  const bridgeDirIdentities = new Map();
  const requestWorkIds = new Map();
  let entries = null;
  let catalogLoad = null;
  let catalogQueue = Promise.resolve();
  const pickerRequests = new Set();
  // Only the host records the bytes that were actually opened or written.
  const savedProjectDigests = new Map();
  let saveQueue = Promise.resolve();
  let dirty = false;
  let pendingClose = null;
  let rendererAvailable = true;
  let trackedContents = null;
  function watchRenderer() {
    const contents = getWindow()?.webContents;
    if (!contents || trackedContents === contents) return;
    trackedContents = contents;
    const unavailable = () => {
      rendererAvailable = false;
      broker.appReady = false;
      delivered.clear();
      const pending = pendingClose;
      pendingClose = null;
      pending?.resolve(null);
    };
    contents.on?.('render-process-gone', unavailable);
    contents.on?.('unresponsive', unavailable);
    contents.on?.('responsive', () => { rendererAvailable = true; broker.markAppReady(); });
    contents.on?.('destroyed', unavailable);
    contents.on?.('did-navigate', unavailable);
  }
  const managed = isManagedRuntimeEnv(env);
  const projectRoot = () => path.join(managed ? env.LUMINA_MANAGED_USER_DATA : app.getPath('userData'), 'projects');
  const managedBridgeRoot = () => (managed ? path.join(path.normalize(env.LUMINA_MANAGED_USER_DATA), 'library') : null);
  const catalogPath = () => path.join(projectRoot(), 'catalog.json');
  let receiptQueue = Promise.resolve();
  let pendingReceiptCount = 0;
  const delivered = new Set();
  const catalog = async () => {
    if (entries) return entries;
    catalogLoad ??= (async () => {
      try {
        const data = await safeReadJsonSingleFd(projectRoot(), 'catalog.json', {
          trustedRoot: projectRoot(),
          dirIdentities: projectDirIdentities,
          maxBytes: 16 * 1024 * 1024,
          env,
        });
        entries = Array.isArray(data) ? data.filter(item => item && typeof item.fileEntryId === 'string' && typeof item.path === 'string') : [];
      } catch (error) {
        if (error && error.code === 'ENOENT') {
          entries = [];
        } else {
          catalogLoad = null;
          throw error;
        }
      }
      return entries;
    })();
    return catalogLoad;
  };
  const persist = async () => {
    const bytes = Buffer.from(JSON.stringify(entries));
    catalogQueue = catalogQueue.catch(() => {}).then(async () => {
      await safeAtomicWrite(catalogPath(), bytes, {
        trustedRoot: projectRoot(),
        dirIdentities: projectDirIdentities,
        env,
      });
    });
    await catalogQueue;
  };
  const remember = async (filePath, metadata = {}) => {
    const resolved = await fs.promises.realpath(validateProjectPath(filePath));
    let rows;
    let loadWarning = null;
    try {
      rows = await catalog();
    } catch (error) {
      rows = [];
      entries = rows;
      loadWarning = `Project catalog read failed: ${error.message}`;
    }
    let entry = rows.find(item => item.path === resolved);
    if (!entry) { entry = { fileEntryId: randomUUID(), path: resolved, pinned: false }; rows.push(entry); }
    for (const key of ['projectId', 'revisionId', 'name', 'modifiedAt']) {
      if (typeof metadata[key] === 'string') entry[key] = metadata[key].slice(0, 512);
    }
    if (Array.isArray(metadata.workflowKinds)) entry.workflowKinds = metadata.workflowKinds.filter(item => typeof item === 'string').slice(0, 64);
    if (typeof metadata.thumbnailDataUrl === 'string' && metadata.thumbnailDataUrl.length <= 96000 && /^data:image\/png;base64,[a-zA-Z0-9+/=]+$/.test(metadata.thumbnailDataUrl)) entry.thumbnailDataUrl = metadata.thumbnailDataUrl;
    entry.lastOpenedAt = new Date().toISOString();
    const older = rows.filter(item => item !== entry).sort((a, b) => Number(b.pinned) - Number(a.pinned) || String(b.lastOpenedAt).localeCompare(String(a.lastOpenedAt)));
    entries = [entry, ...older.slice(0, 127)];
    const retainedIds = new Set(entries.map(item => item.fileEntryId));
    for (const id of savedProjectDigests.keys()) if (!retainedIds.has(id)) savedProjectDigests.delete(id);
    try { await persist(); }
    catch (error) { return { ...entry, catalogWarning: loadWarning || `Project catalog update failed: ${error.message}` }; }
    return { ...entry };
  };
  function trusted(event) {
    if (!isTrustedMainFrameSender(event, getWindow(), getTrustedUrl())) throw new Error('Project access denied');
  }
  function handle(channel, action) { ipcMain.handle(channel, (event, ...args) => { trusted(event); return action(...args); }); }
  broker.on('state', value => {
    if (managed) {
      let safeRequestId;
      try { safeRequestId = validateRequestId(value.requestId); } catch (_) { safeRequestId = null; }
      if (safeRequestId) {
        const currentInstanceId = typeof getInstanceId === 'function' ? getInstanceId() : null;
        const currentLibraryId = typeof getLibraryId === 'function' ? getLibraryId() : null;
        const receipt = Buffer.from(JSON.stringify({
          protocol: 1,
          requestId: safeRequestId,
          state: value.state,
          runtimeKey: env.LUMINA_MANAGED_RUNTIME_KEY,
          ...(currentInstanceId ? { instanceId: currentInstanceId } : {}),
          ...(currentLibraryId ? { libraryId: currentLibraryId } : {}),
          ...(requestWorkIds.get(safeRequestId) ? { workId: requestWorkIds.get(safeRequestId) } : {}),
        }));
        pendingReceiptCount += 1;
        receiptQueue = receiptQueue.catch(() => {}).then(async () => {
          try {
            const directory = path.join(projectRoot(), 'open-requests');
            await safeAtomicWrite(path.join(directory, `${safeRequestId}.json`), receipt, {
              trustedRoot: projectRoot(),
              dirIdentities: projectDirIdentities,
            });
          } finally {
            pendingReceiptCount = Math.max(0, pendingReceiptCount - 1);
          }
        });
        void receiptQueue.catch(() => {});
      }
    }
    if ((value.state === 'opening' && value.result?.bytes) || value.state === 'failed') {
      if (!delivered.has(value.requestId) && !pickerRequests.has(value.requestId)) {
        const forwardedWorkId = requestWorkIds.get(value.requestId);
        getWindow()?.webContents.send('project-open', forwardedWorkId ? { ...value, workId: forwardedWorkId } : value);
      }
      delivered.add(value.requestId);
    }
  });
  async function request(filePath, requestId = randomUUID()) {
    validateProjectPath(filePath);
    if ([...broker.entries.values()].filter(entry => ['received', 'awaiting-user', 'opening'].includes(entry.state)).length >= 16) throw new Error('Too many pending project opens');
    for (const [id, entry] of broker.entries) {
      if (broker.entries.size <= 64) break;
      if (['opened', 'limited', 'failed', 'cancelled'].includes(entry.state)) { broker.entries.delete(id); delivered.delete(id); }
    }
    const result = await broker.request({ projectPath: filePath, requestId });
    return result;
  }
  async function enqueueProject(open, options = {}) {
    if (!open) return null;
    const isColdStart = Boolean(options.isColdStart);
    const hasManagedForwardFields = Boolean(
      open.targetRuntimeKey ||
      open.targetInstanceId ||
      open.sessionNonce ||
      open.libraryId ||
      open.nonce ||
      options.isManagedForward,
    );

    if (managed && hasManagedForwardFields) {
      // P1-6: Managed forwarded project open requires strict UUID requestId, full target identity,
      // persistent anti-replay claim, and NEVER overwrites another instance's receipt on mismatch!
      let safeRequestId;
      try {
        safeRequestId = validateUuid(String(open.requestId || '').trim(), 'requestId');
      } catch (_) {
        return { state: 'failed', code: 'invalid_request_id', error: 'Managed project forward requires a canonical UUID requestId' };
      }

      const currentRuntimeKey = env.LUMINA_MANAGED_RUNTIME_KEY;
      const currentInstanceId = typeof getInstanceId === 'function' ? getInstanceId() : null;
      const currentSessionNonce = typeof getSessionNonce === 'function' ? getSessionNonce() : null;
      const currentLibraryId = typeof getLibraryId === 'function' ? getLibraryId() : null;

      if (!open.targetRuntimeKey || String(open.targetRuntimeKey).trim() !== currentRuntimeKey) {
        return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target runtimeKey mismatch' };
      }
      if (!isColdStart) {
        if (!open.targetInstanceId || !currentInstanceId || String(open.targetInstanceId).trim() !== currentInstanceId) {
          return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target instanceId mismatch' };
        }
        if (currentSessionNonce && (!open.sessionNonce || String(open.sessionNonce).trim() !== currentSessionNonce)) {
          return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target sessionNonce mismatch' };
        }
      } else {
        if (open.targetInstanceId && (!currentInstanceId || String(open.targetInstanceId).trim() !== currentInstanceId)) {
          return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target instanceId mismatch' };
        }
        if (open.sessionNonce && (!currentSessionNonce || String(open.sessionNonce).trim() !== currentSessionNonce)) {
          return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target sessionNonce mismatch' };
        }
      }
      if (open.libraryId !== undefined && open.libraryId !== null && open.libraryId !== '') {
        if (!UUID_RE.test(String(open.libraryId)) || !currentLibraryId || String(open.libraryId).toLowerCase() !== currentLibraryId.toLowerCase()) {
          return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Target libraryId mismatch' };
        }
      } else if (!isColdStart) {
        return { requestId: safeRequestId, state: 'failed', code: 'target_instance_mismatch', error: 'Missing required libraryId for running-instance project forward' };
      }

      // R8 P1-5: Distinguish absent workId from explicitly provided invalid workId.
      // Reject invalid workId BEFORE persisting any claim lock, consuming any nonce, or entering opening.
      let safeWorkId = null;
      if (Object.prototype.hasOwnProperty.call(open, 'workId') && open.workId !== undefined && open.workId !== null) {
        if (typeof open.workId !== 'string' || !UUID_RE.test(open.workId.trim())) {
          return {
            requestId: safeRequestId,
            state: 'failed',
            code: 'invalid_work_id',
            error: 'Managed project forward workId must be a canonical UUID when provided',
          };
        }
        safeWorkId = open.workId.trim().toLowerCase();
      }

      const bridgeRoot = managedBridgeRoot();
      if (bridgeRoot) {
        const claimBytes = Buffer.from(JSON.stringify({
          pid: process.pid,
          instanceId: currentInstanceId,
          claimedAt: new Date().toISOString(),
        }));
        const claimed = await safeClaimExclusiveFile(
          path.join(bridgeRoot, 'claims'),
          `project-${safeRequestId}.lock`,
          claimBytes,
          { trustedRoot: bridgeRoot, dirIdentities: bridgeDirIdentities },
        );
        if (!claimed) {
          return { requestId: safeRequestId, state: 'failed', code: 'already_claimed', error: 'Managed project request already claimed' };
        }
        if (typeof open.nonce === 'string' && open.nonce.trim()) {
          const nonceDigest = createHash('sha256').update(open.nonce.trim()).digest('hex');
          const claimedNonce = await safeClaimExclusiveFile(
            path.join(bridgeRoot, 'nonces'),
            `project-${nonceDigest}.lock`,
            claimBytes,
            { trustedRoot: bridgeRoot, dirIdentities: bridgeDirIdentities },
          );
          if (!claimedNonce) {
            return { requestId: safeRequestId, state: 'failed', code: 'replayed_nonce', error: 'Project request nonce already consumed' };
          }
        }
      }
      if (safeWorkId) {
        requestWorkIds.set(safeRequestId, safeWorkId);
      }
      try {
        return await request(open.projectPath, safeRequestId);
      } catch (error) {
        getWindow()?.webContents.send('project-open', { state: 'failed', error: error.message });
        return { requestId: safeRequestId, state: 'failed', error: error.message };
      }
    }

    // Legacy local open (standalone CLI, macOS open-file, or unmanaged direct open)
    if (open.targetRuntimeKey || open.targetInstanceId) {
      const currentRuntimeKey = managed ? env.LUMINA_MANAGED_RUNTIME_KEY : null;
      const currentInstanceId = typeof getInstanceId === 'function' ? getInstanceId() : null;
      const runtimeMismatch = Boolean(
        open.targetRuntimeKey && (!currentRuntimeKey || open.targetRuntimeKey !== currentRuntimeKey),
      );
      const instanceMismatch = Boolean(
        open.targetInstanceId && (!currentInstanceId || open.targetInstanceId !== currentInstanceId),
      );
      if (runtimeMismatch || instanceMismatch) {
        // NEVER overwrite another instance's receipt!
        return { state: 'failed', code: 'target_instance_mismatch' };
      }
    }
    if (managed && typeof open.requestId === 'string' && open.requestId.trim()) {
      // P1-6: Legacy local entry in managed mode MUST NOT overwrite an existing UUID receipt!
      let safeLegacyId = null;
      try { safeLegacyId = validateRequestId(open.requestId.trim()); } catch (_) { safeLegacyId = null; }
      if (safeLegacyId) {
        try {
          const existingReceipt = safeReadJsonSingleFdSync(
            path.join(projectRoot(), 'open-requests'),
            `${safeLegacyId}.json`,
            { trustedRoot: projectRoot(), dirIdentities: projectDirIdentities, env },
          );
          if (existingReceipt) {
            return {
              requestId: safeLegacyId,
              state: 'failed',
              code: 'already_claimed',
              error: 'Refusing to overwrite existing project open receipt via legacy local entry',
            };
          }
        } catch (err) {
          if (!err || err.code !== 'ENOENT') {
            return {
              requestId: safeLegacyId,
              state: 'failed',
              code: 'already_claimed',
              error: 'Unable to verify existing project open receipt safely',
            };
          }
        }
      }
    }
    try {
      return await request(open.projectPath, open.requestId);
    } catch (error) {
      getWindow()?.webContents.send('project-open', { state: 'failed', error: error.message });
      return { state: 'failed', error: error.message };
    }
  }
  function enqueueArgv(argv, options = {}) { return enqueueProject(projectOpenFromArgv(argv), options); }
  app.on('open-file', (event, filePath) => {
    if (/\.lum$/i.test(filePath)) {
      event.preventDefault();
      enqueueProject({ projectPath: filePath });
    }
  });
  handle('projects-ready', () => {
    watchRenderer(); rendererAvailable = true;
    broker.markAppReady();
    // Navigation can interrupt the renderer between receipt and commit.
    for (const entry of broker.entries.values()) {
      if (entry.result?.bytes && !delivered.has(entry.requestId) && !pickerRequests.has(entry.requestId)
        && ['opening', 'awaiting-user'].includes(entry.state)) {
        const forwardedWorkId = requestWorkIds.get(entry.requestId);
        getWindow()?.webContents.send('project-open', {
          ...broker.get(entry.requestId),
          state: 'opening',
          ...(forwardedWorkId ? { workId: forwardedWorkId } : {}),
        });
        delivered.add(entry.requestId);
      }
    }
    return true;
  });
  handle('projects-progress', (id, state) => broker.progress(id, state));
  handle('projects-dirty', value => { dirty = value === true; return true; });
  handle('projects-close-answer', (id, accepted) => {
    if (!pendingClose || pendingClose.id !== id) return false;
    const pending = pendingClose;
    pendingClose = null;
    pending.resolve(accepted === true);
    return true;
  });
  handle('projects-open', async requestId => {
    const result = await dialog.showOpenDialog(getWindow(), { defaultPath: dialogDirectories?.resolveInitialDirectory('project'), properties: ['openFile'], filters: [{ name: 'Lumina project', extensions: ['lum'] }] });
    if (result.canceled || !result.filePaths[0]) return { state: 'cancelled' };
    dialogDirectories?.rememberPath('project', result.filePaths[0]);
    requestId = requestId || randomUUID();
    pickerRequests.add(requestId);
    try { return await request(result.filePaths[0], requestId); }
    finally { pickerRequests.delete(requestId); }
  });
  handle('projects-open-entry', async fileEntryId => {
    const entry = (await catalog()).find(item => item.fileEntryId === fileEntryId);
    if (!entry) throw new Error('Unknown project file');
    const requestId = randomUUID();
    pickerRequests.add(requestId);
    try { return await request(entry.path, requestId); }
    finally { pickerRequests.delete(requestId); }
  });
  handle('projects-complete', async (requestId, state, metadata) => {
    const response = broker.get(requestId);
    if (!response || !['opened', 'limited', 'failed', 'cancelled'].includes(state)) return false;
    if (state === 'cancelled') {
      const accepted = broker.cancel(requestId);
      if (accepted) releaseBytes(requestId);
      return accepted;
    }
    const accepted = broker.complete(requestId, { state });
    if (accepted && ['opened', 'limited'].includes(state)) {
      const filePath = response.result.path;
      const digest = projectDigest(response.result.bytes);
      releaseBytes(requestId, filePath);
      const entry = await remember(filePath, metadata);
      savedProjectDigests.set(entry.fileEntryId, digest);
      const resolvedWorkId = (typeof metadata?.workId === 'string' && UUID_RE.test(metadata.workId.trim()))
        ? metadata.workId.trim().toLowerCase()
        : (requestWorkIds.get(requestId) || undefined);
      requestWorkIds.delete(requestId);
      if (typeof onExternalSaved === 'function') {
        void Promise.resolve(onExternalSaved({
          externalPath: entry.path,
          via: 'project_open',
          title: entry.name,
          ...(resolvedWorkId ? { workId: resolvedWorkId } : {}),
          projectId: entry.projectId,
          revisionId: entry.revisionId,
          expectedSha256: digest,
          formatHint: 'lumina',
          kind: 'project',
        })).catch(() => {});
      }
      return entry;
    }
    if (accepted) releaseBytes(requestId);
    return accepted;
  });
  async function saveProject({ bytes, fileEntryId, suggestedName, metadata, bundle = false }) {
    if (!(bytes instanceof Uint8Array) || bytes.byteLength > MAX_PROJECT_BYTES || bytes.byteLength < 4 || bytes[0] !== 0x50 || bytes[1] !== 0x4b) throw new Error('Invalid project bytes');
    // Read the catalog before touching the destination, so a corrupt index
    // cannot turn an already-written project into an unacknowledged save.
    const rows = bundle ? [] : await catalog();
    const entry = fileEntryId ? rows.find(item => item.fileEntryId === fileEntryId) : null;
    if (fileEntryId && !entry) throw new Error('Unknown project file');
    let target = entry?.path;
    if (!target) {
      const dir = dialogDirectories?.resolveInitialDirectory('project', getDefaultDirectory());
      const defaultPath = path.join(dir || '', path.basename(suggestedName || 'Untitled.lum'));
      const result = await dialog.showSaveDialog(getWindow(), { defaultPath, filters: [{ name: bundle ? 'Lumina bundle' : 'Lumina project', extensions: [bundle ? 'zip' : 'lum'] }] });
      if (result.canceled || !result.filePath) return { state: 'cancelled' };
      target = result.filePath;
    }
    if (!bundle) validateProjectPath(target);
    if (typeof isForbiddenSaveTarget === 'function' && isForbiddenSaveTarget(target)) {
      throw new Error('Cannot save project inside the managed library or transient workspace directory.');
    }
    if (entry && !bundle) {
      const expected = savedProjectDigests.get(entry.fileEntryId);
      let actual;
      try { actual = await readProjectDigest(target); }
      catch (_) { throw new Error('The project file is missing or unreadable. Use Save As to preserve your changes.'); }
      if (!expected || expected !== actual) {
        throw new Error('The project file has changed outside Lumina. Use Save As to preserve your changes, or reopen the file.');
      }
    }
    const contents = Buffer.from(bytes);
    await atomicWrite(target, contents);
    if (!entry) dialogDirectories?.rememberPath('project', target);
    if (bundle) return { state: 'saved', entry: null };
    const saved = await remember(target, metadata);
    const digest = projectDigest(contents);
    savedProjectDigests.set(saved.fileEntryId, digest);
    const savedWorkId = (typeof metadata?.workId === 'string' && UUID_RE.test(metadata.workId.trim()))
      ? metadata.workId.trim().toLowerCase()
      : undefined;
    if (typeof onExternalSaved === 'function') {
      void Promise.resolve(onExternalSaved({
        externalPath: saved.path,
        via: 'project_save',
        title: saved.name,
        ...(savedWorkId ? { workId: savedWorkId } : {}),
        projectId: saved.projectId,
        revisionId: saved.revisionId,
        expectedSha256: digest,
        formatHint: 'lumina',
        kind: 'project',
      })).catch(() => {});
    }
    return { state: 'saved', entry: saved };
  }
  handle('projects-save', payload => {
    // Serialize native saves so two renderer requests cannot race the baseline.
    const result = saveQueue.then(() => saveProject(payload));
    saveQueue = result.catch(() => {});
    return result;
  });
  handle('projects-catalog', async () => (await catalog()).map(item => ({ ...item })));
  handle('projects-update-entry', async (fileEntryId, change) => {
    const rows = await catalog();
    const entry = rows.find(item => item.fileEntryId === fileEntryId);
    if (!entry) return;
    if (change === 'remove') {
      entries = rows.filter(item => item !== entry);
      savedProjectDigests.delete(fileEntryId);
    }
    else if (change === 'pin') entry.pinned = !entry.pinned;
    else if (change === 'locate') { shell.showItemInFolder(entry.path); return; }
    else throw new Error('Invalid project catalog action');
    await persist();
  });
  function releaseBytes(id, filePath) {
    const entry = broker.entries.get(id);
    entry.result = filePath ? { path: filePath } : null;
    entry.promise = Promise.resolve(broker.get(id));
    entry.resolveInitial = null;
  }
  function confirmProjectClose() {
    watchRenderer();
    if (!dirty || !rendererAvailable || getWindow()?.webContents.isCrashed?.()) return Promise.resolve(null);
    if (pendingClose) return pendingClose.promise;
    const id = randomUUID();
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    pendingClose = { id, resolve, promise };
    const window = getWindow();
    if (!window || window.isDestroyed()) { pendingClose = null; resolve(false); }
    else {
      const cancelled = () => { if (pendingClose?.id === id) { pendingClose = null; resolve(false); } };
      window.webContents.once?.('destroyed', cancelled);
      void promise.finally(() => window.webContents.removeListener?.('destroyed', cancelled));
      window.webContents.send('project-close-request', id);
    }
    return promise;
  }
  return {
    enqueueArgv,
    enqueueProject,
    broker,
    confirmProjectClose,
    hasPendingReceipts: () => pendingReceiptCount > 0,
    flushReceipts: () => receiptQueue,
  };
}

module.exports = { createProjectsHost, projectOpenFromArgv, atomicWrite };
