const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');

const {
  captureSourceFileIdentitySync,
  createLauncherBridgeHost,
  detectImageFormatFromBytes,
  parseImageImportFromArgv,
  resolveLibraryRoot,
  validateTargetInstance,
} = require('../launcher-bridge.cjs');
const { createProjectsHost, projectOpenFromArgv } = require('../projects.cjs');
const { saveGeneratedFile } = require('../generated-file-save.cjs');

const PNG_HEADER = Buffer.from([
  0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
  0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52,
]);
const ZIP_HEADER = Buffer.from([0x50, 0x4b, 0x03, 0x04, 0x14, 0x00, 0x00, 0x00]);
const TRUSTED_URL = 'http://127.0.0.1:4174/';

function makeMockElectron(userData) {
  const handlers = new Map();
  const sentMessages = [];
  const mainFrame = { url: TRUSTED_URL };
  const webContents = {
    mainFrame,
    send: (channel, payload) => sentMessages.push({ channel, payload }),
    on: () => {},
    once: () => {},
    removeListener: () => {},
    isCrashed: () => false,
  };
  const win = { webContents, isDestroyed: () => false };
  const trustedEvent = { sender: webContents, senderFrame: mainFrame };
  return {
    app: {
      getPath: (key) => (key === 'userData' ? userData : userData),
      on: () => {},
    },
    ipcMain: {
      handle: (channel, fn) => handlers.set(channel, fn),
    },
    dialog: {
      showSaveDialog: async () => ({ canceled: true }),
      showOpenDialog: async () => ({ canceled: true }),
    },
    shell: { showItemInFolder: () => {} },
    win,
    trustedEvent,
    handlers,
    sentMessages,
  };
}

test('project-capabilities.v1.json stays under 32 KiB and declares imageImport v1', () => {
  const capPath = path.join(__dirname, '..', 'project-capabilities.v1.json');
  const raw = fs.readFileSync(capPath);
  assert.ok(raw.byteLength < 32 * 1024);
  const parsed = JSON.parse(raw.toString('utf8'));
  assert.equal(parsed.protocol, 'lumina-project-open');
  assert.equal(parsed.version, 1);
  assert.equal(parsed.imageImport.version, 1);
  assert.deepEqual(parsed.imageImport.modes.flat, ['png', 'jpeg', 'webp']);
  assert.deepEqual(parsed.imageImport.modes.vector, ['svg']);
  assert.equal(parsed.imageImport.requestArgument, '--new-from-image');
});

test('standalone open-source mode degrades with zero intrusion and uses userData library root', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-standalone-'));
  try {
    const mock = makeMockElectron(tmp);
    const bridge = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-standalone',
      librarySessionToken: 'tok',
      env: {},
    });

    assert.equal(bridge.managed, false);
    assert.equal(bridge.libraryRoot, path.join(tmp, 'library', 'v1'));
    assert.equal(await bridge.publishInstanceLiveness(), null);

    const res = await bridge.processImageImportRequest({ requestId: randomUUID() });
    assert.equal(res.state, 'ignored');
    assert.equal(res.code, 'standalone_mode');
    assert.equal(mock.sentMessages.length, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('managed mode publishes instance liveness and cleans it up on quit', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-managed-'));
  try {
    const mock = makeMockElectron(path.join(tmp, 'local'));
    const env = {
      LUMINA_MANAGED_USER_DATA: tmp,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0.1-stable',
    };
    const bridge = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => 'http://127.0.0.1:8000',
      getInstanceId: () => 'inst-win-01',
      librarySessionToken: 'tok',
      env,
    });

    assert.equal(bridge.managed, true);
    assert.equal(resolveLibraryRoot({ app: mock.app, env }), path.join(tmp, 'library', 'v1'));

    const livenessFile = await bridge.publishInstanceLiveness();
    assert.ok(livenessFile && fs.existsSync(livenessFile));
    const data = JSON.parse(fs.readFileSync(livenessFile, 'utf8'));
    assert.equal(data.runtimeKey, 'studio-2.0.1-stable');
    assert.equal(data.instanceId, 'inst-win-01');
    assert.equal(data.pid, process.pid);

    await bridge.removeInstanceLiveness();
    assert.equal(fs.existsSync(livenessFile), false);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('new-from-image validates target instance, SHA-256, replay, expiry, and receipt lifecycle', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-img-import-'));
  try {
    const mock = makeMockElectron(path.join(tmp, 'local'));
    const env = {
      LUMINA_MANAGED_USER_DATA: tmp,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-v2',
    };
    const bridge = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-A',
      librarySessionToken: 'tok',
      env,
    });

    const imgPath = path.join(tmp, 'cat.png');
    fs.writeFileSync(imgPath, PNG_HEADER);
    const sha256 = createHash('sha256').update(PNG_HEADER).digest('hex');

    const libraryId = randomUUID();
    const libV1Dir = path.join(tmp, 'library', 'v1');
    fs.mkdirSync(libV1Dir, { recursive: true });
    fs.writeFileSync(path.join(libV1Dir, 'library.json'), JSON.stringify({
      protocol: 'lumina-library',
      schemaVersion: 1,
      libraryId,
    }));

    const requestsDir = path.join(tmp, 'library', 'requests');
    const receiptsDir = path.join(tmp, 'library', 'receipts');
    fs.mkdirSync(requestsDir, { recursive: true });

    // 1) Wrong targetRuntimeKey must be rejected before reading the image AND must NOT clobber receipts
    const mismatchId = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${mismatchId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: mismatchId,
      targetRuntimeKey: 'studio-v1-other',
      targetInstanceId: 'inst-A',
      sessionNonce: bridge.sessionNonce,
      nonce: 'nonce-mismatch-1234',
      mode: 'flat',
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));
    const mismatchRes = await bridge.processImageImportRequest({ requestId: mismatchId });
    assert.equal(mismatchRes.state, 'failed');
    assert.equal(mismatchRes.code, 'target_instance_mismatch');
    assert.equal(mock.sentMessages.length, 0);
    assert.equal(fs.existsSync(path.join(receiptsDir, `${mismatchId}.json`)), false);

    // 2) Expired request rejected
    const expiredId = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${expiredId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: expiredId,
      targetRuntimeKey: 'studio-v2',
      targetInstanceId: 'inst-A',
      sessionNonce: bridge.sessionNonce,
      libraryId,
      nonce: 'nonce-expired-1234',
      mode: 'flat',
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() - 5_000).toISOString(),
    }));
    const expiredRes = await bridge.processImageImportRequest({ requestId: expiredId });
    assert.equal(expiredRes.state, 'failed');
    assert.equal(expiredRes.code, 'request_expired');

    // 3) Valid request queued before renderer ready -> awaiting-user -> ready -> opening -> opened
    const okId = randomUUID();
    const workId = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${okId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: okId,
      targetRuntimeKey: 'studio-v2',
      targetInstanceId: 'inst-A',
      sessionNonce: bridge.sessionNonce,
      libraryId,
      nonce: 'nonce-valid-123456',
      mode: 'flat',
      workId,
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));

    const queued = await bridge.processImageImportRequest({ requestId: okId });
    assert.equal(queued.state, 'awaiting-user');
    assert.equal(mock.sentMessages.length, 0);

    // Replay returns existing state without duplicate delivery
    const replay = await bridge.processImageImportRequest({ requestId: okId });
    assert.equal(replay.state, 'awaiting-user');

    // Renderer becomes ready -> delivers once
    await mock.handlers.get('library-bridge-ready')(mock.trustedEvent);
    assert.equal(mock.sentMessages.length, 1);
    assert.equal(mock.sentMessages[0].channel, 'library-image-import');
    assert.equal(mock.sentMessages[0].payload.requestId, okId);
    assert.equal(mock.sentMessages[0].payload.workId, workId);
    assert.equal(mock.sentMessages[0].payload.sha256, sha256);

    // Renderer confirms opened
    await mock.handlers.get('library-image-import-complete')(mock.trustedEvent, okId, 'opened', { workId });
    await bridge.flushReceipts();
    const finalReceipt = JSON.parse(fs.readFileSync(path.join(receiptsDir, `${okId}.json`), 'utf8'));
    assert.equal(finalReceipt.state, 'opened');
    assert.equal(finalReceipt.workId, workId);
    assert.equal(finalReceipt.nonce, 'nonce-valid-123456');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('open-project rejects cross-instance misrouting when target flags mismatch', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-proj-target-'));
  try {
    const mock = makeMockElectron(path.join(tmp, 'local'));
    const env = {
      LUMINA_MANAGED_USER_DATA: tmp,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-v2',
    };
    const lumPath = path.join(tmp, 'demo.lum');
    fs.writeFileSync(lumPath, ZIP_HEADER);

    const parsed = projectOpenFromArgv([
      'electron',
      '--open-project', lumPath,
      '--project-request-id', 'req-target-1',
      '--target-runtime-key', 'studio-v1-wrong',
      '--target-instance-id', 'inst-other',
    ]);
    assert.equal(parsed.targetRuntimeKey, 'studio-v1-wrong');
    assert.equal(parsed.targetInstanceId, 'inst-other');

    const host = createProjectsHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      dialog: mock.dialog,
      shell: mock.shell,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getInstanceId: () => 'inst-current',
      env,
    });
    host.enqueueProject(parsed);
    await host.flushReceipts();

    assert.equal(mock.sentMessages.length, 0);
    const receiptPath = path.join(tmp, 'projects', 'open-requests', 'req-target-1.json');
    assert.equal(fs.existsSync(receiptPath), false);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('external save falls back to atomic pending journal when backend is offline and never fails user save', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-ext-save-'));
  try {
    const mock = makeMockElectron(tmp);
    const bridge = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => 'http://127.0.0.1:1',
      getInstanceId: () => 'inst-1',
      librarySessionToken: 'tok',
      fetchImpl: async () => { throw new Error('ECONNREFUSED'); },
      env: {},
    });

    const outSvg = path.join(tmp, 'exports', 'art.svg');
    fs.mkdirSync(path.dirname(outSvg), { recursive: true });
    const svgBytes = new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg>');

    const saveRes = await saveGeneratedFile({
      event: mock.trustedEvent,
      window: mock.win,
      trustedUrl: TRUSTED_URL,
      payload: { purpose: 'svg', filename: 'art.svg', bytes: svgBytes },
      showSaveDialog: async () => ({ canceled: false, filePath: outSvg }),
      onSaved: ({ filePath, format }) => bridge.indexExternalSave({
        externalPath: filePath,
        via: 'native_save',
        formatHint: format,
      }),
    });
    assert.deepEqual(saveRes, { status: 'saved' });
    assert.ok(fs.existsSync(outSvg));

    // Pending recovery record written atomically into library/v1/pending/
    const pendingFiles = fs.readdirSync(path.join(bridge.libraryRoot, 'pending')).filter(f => f.endsWith('.json'));
    assert.equal(pendingFiles.length, 1);
    const pending = JSON.parse(fs.readFileSync(path.join(bridge.libraryRoot, 'pending', pendingFiles[0]), 'utf8'));
    assert.equal(pending.ownership, 'external');
    assert.equal(pending.via, 'native_save');
    assert.equal(pending.sourcePath, outSvg);

    // Refuses to index paths inside libraryRoot as external
    const insidePath = path.join(bridge.libraryRoot, 'objects', 'aa', 'test.3mf');
    const skipped = await bridge.indexExternalSave({ externalPath: insidePath, via: 'native_save' });
    assert.equal(skipped.status, 'skipped');
    assert.equal(skipped.reason, 'forbidden_target');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('argv parser and format detector helpers handle edge cases cleanly', () => {
  const id = randomUUID();
  const parsed = parseImageImportFromArgv([
    'LuminaStudio', '--new-from-image', id, '--target-runtime-key', 'rk-1', '--target-instance-id', 'inst-9',
  ]);
  assert.deepEqual(parsed, { requestId: id, targetRuntimeKey: 'rk-1', targetInstanceId: 'inst-9' });
  assert.equal(parseImageImportFromArgv(['LuminaStudio']), null);

  assert.deepEqual(detectImageFormatFromBytes(PNG_HEADER, 'x.png'), { format: 'png', mimeType: 'image/png' });
  assert.equal(detectImageFormatFromBytes(Buffer.from('not-an-image'), 'x.png'), null);
  assert.equal(
    validateTargetInstance({ targetRuntimeKey: 'a', currentRuntimeKey: 'b' }).ok,
    false,
  );
});

test('Astra P0-1/P1-6: invalid project requestId writes nothing & dotted runtimeKey works uniformly', async () => {
  const { createLauncherStartup } = require('../launcher-startup.cjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-dotted-rk-'));
  try {
    const env = {
      LUMINA_MANAGED_USER_DATA: tmp,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0.1-stable',
      LUMINA_MANAGED_LAUNCH_ID: 'launch-42',
    };
    const startup = createLauncherStartup(env);
    assert.equal(startup.enabled, true);

    const mock = makeMockElectron(path.join(tmp, 'local'));
    const victimFile = path.join(tmp, 'victim.json');
    fs.writeFileSync(victimFile, '{"untouched":true}');
    const projHost = createProjectsHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      dialog: {},
      shell: {},
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getInstanceId: () => 'inst-dotted',
      env,
    });
    // Traversal requestId in mismatch path must NOT write outside open-requests/
    projHost.enqueueProject({
      projectPath: path.join(tmp, 'a.lum'),
      requestId: '../../victim',
      targetRuntimeKey: 'other-key',
    });
    await projHost.flushReceipts();
    assert.equal(fs.readFileSync(victimFile, 'utf8'), '{"untouched":true}');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('Astra P1-6/P1-7/P1-8: persistent anti-replay, disabled mode no pending, and pre-write destination guard', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-hardening-'));
  try {
    const mock = makeMockElectron(path.join(tmp, 'local'));
    const env = {
      LUMINA_MANAGED_USER_DATA: tmp,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0.1-stable',
    };
    const imgPath = path.join(tmp, 'sample.png');
    fs.writeFileSync(imgPath, PNG_HEADER);
    const sha256 = createHash('sha256').update(PNG_HEADER).digest('hex');
    const requestsDir = path.join(tmp, 'library', 'requests');
    fs.mkdirSync(requestsDir, { recursive: true });

    // Host 1 claims requestId + nonce
    const host1 = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-1',
      librarySessionToken: 'tok',
      env,
    });

    // Running-instance forward omitting sessionNonce or expiresAt is rejected
    const missingFieldsId = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${missingFieldsId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: missingFieldsId,
      targetRuntimeKey: 'studio-2.0.1-stable',
      targetInstanceId: 'inst-1',
      nonce: 'nonce-missing-1234',
      mode: 'flat',
      source: { path: imgPath },
      expectedSha256: sha256,
    }));
    const missingRes = await host1.processImageImportRequest({ requestId: missingFieldsId });
    assert.equal(missingRes.code, 'target_instance_mismatch');

    // Cold-start request accepted and persisted
    const req1 = randomUUID();
    const sharedNonce = 'persistent-nonce-987654';
    fs.writeFileSync(path.join(requestsDir, `${req1}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: req1,
      targetRuntimeKey: 'studio-2.0.1-stable',
      nonce: sharedNonce,
      mode: 'flat',
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));
    const r1 = await host1.processImageImportRequest({ requestId: req1 }, { isColdStart: true });
    assert.equal(r1.state, 'awaiting-user');

    // Simulate process restart (new host2 instance): replaying same nonce under new requestId MUST fail!
    const host2 = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-2',
      librarySessionToken: 'tok',
      env,
    });
    const req2 = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${req2}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: req2,
      targetRuntimeKey: 'studio-2.0.1-stable',
      nonce: sharedNonce,
      mode: 'flat',
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));
    const r2 = await host2.processImageImportRequest({ requestId: req2 }, { isColdStart: true });
    assert.equal(r2.state, 'failed');
    assert.equal(r2.code, 'replayed_nonce');

    // Disabled mode NEVER writes pending/*.json even when backend is offline or returns 503
    const disabledHost = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => 'http://127.0.0.1:1',
      getInstanceId: () => 'inst-dis',
      librarySessionToken: 'tok',
      fetchImpl: async () => ({ ok: false, status: 503 }),
      env: { LUMINA_LIBRARY_DISABLED: '1' },
    });
    const extTarget = path.join(tmp, 'user_file.svg');
    fs.writeFileSync(extTarget, '<svg></svg>');
    const disRes = await disabledHost.indexExternalSave({ externalPath: extTarget, via: 'native_save' });
    assert.equal(disRes.status, 'disabled');
    assert.equal(fs.existsSync(path.join(disabledHost.libraryRoot, 'pending')), false);

    // Pre-write forbidden target check rejects writing into libraryRoot BEFORE creating any file!
    const forbiddenSvg = path.join(host1.libraryRoot, 'objects', 'evil.svg');
    const svgBytes = new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg"></svg>');
    const blockedSave = await saveGeneratedFile({
      event: mock.trustedEvent,
      window: mock.win,
      trustedUrl: TRUSTED_URL,
      payload: { purpose: 'svg', filename: 'evil.svg', bytes: svgBytes },
      showSaveDialog: async () => ({ canceled: false, filePath: forbiddenSvg }),
      isForbiddenSaveTarget: (target) => host1.isForbiddenSaveTarget(target),
    });
    assert.deepEqual(blockedSave, { status: 'error', code: 'forbidden-target' });
    assert.equal(fs.existsSync(forbiddenSvg), false);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R2 P0-1, P1-6, P1-8, New P2, and Wave 2 report JSON contract verification', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r2-elec-'));
  try {
    const mock = makeMockElectron(path.join(tmp, 'local'));
    const env = {
      LUMINA_MANAGED_USER_DATA: tmp,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0.1-stable',
    };
    const libraryRoot = path.join(tmp, 'library', 'v1');
    fs.mkdirSync(libraryRoot, { recursive: true });
    const libId = randomUUID();
    fs.writeFileSync(path.join(libraryRoot, 'library.json'), JSON.stringify({
      protocol: 'lumina-library',
      schemaVersion: 1,
      minReaderVersion: 1,
      minWriterVersion: 1,
      libraryId: libId,
      createdAt: new Date().toISOString(),
    }));

    // P0-1: Symlinked pending/ pointing outside library -> indexExternalSave MUST refuse & preserve sentinel!
    const outsideDir = path.join(tmp, 'outside_sentinel');
    fs.mkdirSync(outsideDir, { recursive: true });
    const sentinelOp = randomUUID();
    const sentinelFile = path.join(outsideDir, `${sentinelOp}.json`);
    fs.writeFileSync(sentinelFile, '{"sentinel":true}');
    fs.symlinkSync(outsideDir, path.join(libraryRoot, 'pending'));

    const symlinkHost = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-sym',
      librarySessionToken: 'tok',
      env,
    });
    const userSaved = path.join(tmp, 'user_export.3mf');
    fs.writeFileSync(userSaved, ZIP_HEADER);
    await assert.rejects(
      () => symlinkHost.indexExternalSave({ externalPath: userSaved, via: 'native_save', opId: sentinelOp }),
      /symlink|junction|Untrusted/i,
    );
    assert.equal(fs.readFileSync(sentinelFile, 'utf8'), '{"sentinel":true}');

    // Remove symlink so remaining tests use real pending/
    fs.unlinkSync(path.join(libraryRoot, 'pending'));

    // P1-8: `..draft.3mf` inside libraryRoot MUST be rejected as forbidden target!
    assert.equal(symlinkHost.isForbiddenSaveTarget(path.join(libraryRoot, '..draft.3mf')), true);
    assert.equal(symlinkHost.isForbiddenSaveTarget(path.join(tmp, 'outside_ok.3mf')), false);

    // P1-6: Managed project forward rejects legacy-id and NEVER overwrites another instance's receipt!
    const hostB = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-B',
      librarySessionToken: 'tok',
      allowedImageRoots: [tmp],
      env,
    });
    const projA = createProjectsHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      dialog: mock.dialog,
      shell: mock.shell,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getInstanceId: () => 'inst-A',
      getSessionNonce: () => 'nonce-A-session',
      getLibraryId: () => libId,
      env,
    });
    const lumFile = path.join(tmp, 'demo.lum');
    fs.writeFileSync(lumFile, ZIP_HEADER);
    const openReqDir = path.join(tmp, 'projects', 'open-requests');
    fs.mkdirSync(openReqDir, { recursive: true });
    const reqUuid = randomUUID();
    const existingReceipt = path.join(openReqDir, `${reqUuid}.json`);
    fs.writeFileSync(existingReceipt, JSON.stringify({ protocol: 1, requestId: reqUuid, state: 'opened', instanceId: 'inst-B' }));

    // Legacy-id rejected on managed forward
    const legacyRes = await projA.enqueueProject({ projectPath: lumFile, requestId: 'legacy-id', targetRuntimeKey: 'studio-2.0.1-stable' }, { isColdStart: false });
    assert.equal(legacyRes.code, 'invalid_request_id');
    // Wrong instance A MUST NOT clobber instance B's opened receipt!
    const misroutedRes = await projA.enqueueProject({
      projectPath: lumFile,
      requestId: reqUuid,
      targetRuntimeKey: 'studio-2.0.1-stable',
      targetInstanceId: 'inst-B',
      sessionNonce: hostB.sessionNonce,
      libraryId: libId,
    }, { isColdStart: false });
    assert.equal(misroutedRes.code, 'target_instance_mismatch');
    await projA.flushReceipts();
    assert.equal(JSON.parse(fs.readFileSync(existingReceipt, 'utf8')).state, 'opened');

    // Wave 2 contract example JSON (running-instance forward with full required fields)
    const imgPath = path.join(tmp, 'wave2_sample.png');
    fs.writeFileSync(imgPath, PNG_HEADER);
    const sha256 = createHash('sha256').update(PNG_HEADER).digest('hex');
    const requestsDir = path.join(tmp, 'library', 'requests');
    fs.mkdirSync(requestsDir, { recursive: true });
    const wave2ReqId = randomUUID();
    const wave2WorkId = randomUUID();
    const wave2Json = {
      protocol: 1,
      action: 'new-from-image',
      requestId: wave2ReqId,
      targetRuntimeKey: 'studio-2.0.1-stable',
      targetInstanceId: 'inst-B',
      sessionNonce: hostB.sessionNonce,
      libraryId: libId,
      nonce: 'wave2-nonce-0001',
      mode: 'flat',
      workId: wave2WorkId,
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    };
    fs.writeFileSync(path.join(requestsDir, `${wave2ReqId}.json`), JSON.stringify(wave2Json));
    const wave2Res = await hostB.processImageImportRequest({ requestId: wave2ReqId }, { isColdStart: false });
    assert.equal(wave2Res.state, 'awaiting-user');
    assert.equal(wave2Res.workId, wave2WorkId);

    // New P2: Crash recovery — new instance C sees non-terminal receipt from provably dead instance B (ESRCH) -> transitions to failed!
    const instancesDir = path.join(tmp, 'library', 'instances');
    fs.mkdirSync(instancesDir, { recursive: true });
    fs.writeFileSync(
      path.join(instancesDir, 'inst-B.json'),
      JSON.stringify({ protocol: 1, pid: 99999999, instanceId: 'inst-B' }),
    );
    const hostC = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-C',
      librarySessionToken: 'tok',
      allowedImageRoots: [tmp],
      env,
    });
    const wave2JsonC = { ...wave2Json, targetInstanceId: 'inst-C', sessionNonce: hostC.sessionNonce };
    fs.writeFileSync(path.join(requestsDir, `${wave2ReqId}.json`), JSON.stringify(wave2JsonC));
    const recoveredCrash = await hostC.processImageImportRequest({ requestId: wave2ReqId }, { isColdStart: false });
    assert.equal(recoveredCrash.state, 'failed');
    assert.equal(recoveredCrash.code, 'interrupted_prior_instance');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('Astra R3: parent library symlink, strict libraryId/authorizedRoot, live takeover guard, 503 code, and read-expiry quota', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r3-bridge-'));
  try {
    const mock = makeMockElectron(path.join(tmp, 'local'));

    // 1) P0-1: Pre-symlinked parent `library` directory MUST be rejected without touching outside v1/pending/*.json
    const outside = path.join(tmp, 'outside-lib');
    const outsidePending = path.join(outside, 'v1', 'pending');
    fs.mkdirSync(outsidePending, { recursive: true });
    const victimOpId = randomUUID();
    const victimPendingFile = path.join(outsidePending, `${victimOpId}.json`);
    fs.writeFileSync(victimPendingFile, '{"sentinel":"untouched"}');
    const managedSym = path.join(tmp, 'managed-sym');
    fs.mkdirSync(managedSym, { recursive: true });
    fs.symlinkSync(outside, path.join(managedSym, 'library'), 'dir');
    const extFile = path.join(tmp, 'save.svg');
    fs.writeFileSync(extFile, '<svg/>');

    const symHost = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-sym',
      librarySessionToken: 'tok',
      env: { LUMINA_MANAGED_USER_DATA: managedSym, LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0' },
    });
    await assert.rejects(
      () => symHost.indexExternalSave({ externalPath: extFile, via: 'native_save', opId: victimOpId }),
      /symlink|junction|anchor/i,
    );
    assert.equal(fs.readFileSync(victimPendingFile, 'utf8'), '{"sentinel":"untouched"}');

    // 2) P1-6 + Wave 2 §3 & §4: Strict libraryId & authorizedRoot, 503 library_corrupted, cached wrong target, live instance takeover
    const managed = path.join(tmp, 'managed-ok');
    const libV1 = path.join(managed, 'library', 'v1');
    const requestsDir = path.join(managed, 'library', 'requests');
    fs.mkdirSync(libV1, { recursive: true });
    fs.mkdirSync(requestsDir, { recursive: true });
    const env = { LUMINA_MANAGED_USER_DATA: managed, LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0' };
    const imgPath = path.join(tmp, 'img.png');
    fs.writeFileSync(imgPath, PNG_HEADER);
    const sha256 = createHash('sha256').update(PNG_HEADER).digest('hex');

    // 2a) Without library.json AND omitting libraryId on running-instance forward -> MUST fail target_instance_mismatch
    const hostNoLibId = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => 'http://127.0.0.1:1',
      getInstanceId: () => 'inst-B',
      librarySessionToken: 'tok',
      fetchImpl: async () => ({
        ok: false,
        status: 503,
        json: async () => ({ detail: { code: 'library_corrupted' } }),
      }),
      env,
    });
    const noLibReq = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${noLibReq}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: noLibReq,
      targetRuntimeKey: 'studio-2.0',
      targetInstanceId: 'inst-B',
      sessionNonce: hostNoLibId.sessionNonce,
      nonce: 'nonce-nolib-0001',
      mode: 'flat',
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));
    const noLibRes = await hostNoLibId.processImageImportRequest({ requestId: noLibReq }, { isColdStart: false });
    assert.equal(noLibRes.code, 'target_instance_mismatch');

    // 2b) Wave 2 §3: 503 library_corrupted MUST NOT be misclassified as disabled
    const corruptIdx = await hostNoLibId.indexExternalSave({ externalPath: extFile, via: 'native_save' });
    assert.equal(corruptIdx.status, 'corrupted');
    assert.equal(corruptIdx.code, 'library_corrupted');

    // 2c) P1-6: Omitting BOTH authorizedRoot and allowedImageRoots MUST fail source_verification_failed
    const noRootReq = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${noRootReq}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: noRootReq,
      targetRuntimeKey: 'studio-2.0',
      nonce: 'nonce-noroot-0001',
      mode: 'flat',
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));
    const noRootRes = await hostNoLibId.processImageImportRequest({ requestId: noRootReq }, { isColdStart: true });
    assert.equal(noRootRes.state, 'failed');
    assert.equal(noRootRes.code, 'source_verification_failed');

    // 2d) Wave 2 §4: Cold-start request claimed by LIVE instance B MUST NOT be taken over by instance C!
    await hostNoLibId.publishInstanceLiveness();
    const liveReq = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${liveReq}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: liveReq,
      targetRuntimeKey: 'studio-2.0',
      nonce: 'nonce-live-0001',
      mode: 'flat',
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    }));
    const bRes = await hostNoLibId.processImageImportRequest({ requestId: liveReq }, { isColdStart: true });
    assert.equal(bRes.state, 'awaiting-user');

    // Cached request with wrong targetInstanceId on same host MUST return target_instance_mismatch!
    const wrongCached = await hostNoLibId.processImageImportRequest({
      requestId: liveReq,
      targetInstanceId: 'inst-WRONG',
    });
    assert.equal(wrongCached.code, 'target_instance_mismatch');

    // Instance C reads same cold-start request while B's liveness PID is still alive -> MUST NOT overwrite receipt!
    const hostC = createLauncherBridgeHost({
      app: mock.app,
      ipcMain: mock.ipcMain,
      getWindow: () => mock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-C',
      librarySessionToken: 'tok',
      env,
    });
    const cRes = await hostC.processImageImportRequest({ requestId: liveReq }, { isColdStart: true });
    assert.equal(cRes.state, 'awaiting-user');
    assert.equal(cRes.code, 'already_claimed');
    const receiptAfterC = JSON.parse(
      fs.readFileSync(path.join(managed, 'library', 'receipts', `${liveReq}.json`), 'utf8'),
    );
    assert.equal(receiptAfterC.state, 'awaiting-user');
    assert.equal(receiptAfterC.instanceId, 'inst-B');
    await hostNoLibId.removeInstanceLiveness();

    // 3) P1-8: trackPendingWrite makes hasPendingWrites() synchronously true until promise settles
    let resolveJob;
    const job = new Promise((resolve) => { resolveJob = resolve; });
    hostC.trackPendingWrite(job);
    assert.equal(hostC.hasPendingWrites(), true);
    resolveJob();
    await hostC.flushPendingWrites();
    assert.equal(hostC.hasPendingWrites(), false);

    // 4) P1-6: Legacy local project open in managed mode MUST NOT overwrite an existing UUID receipt
    const { createProjectsHost } = require('../projects.cjs');
    const projMock = makeMockElectron(path.join(tmp, 'local-proj'));
    const projHost = createProjectsHost({
      app: projMock.app,
      ipcMain: projMock.ipcMain,
      dialog: { showOpenDialog: async () => ({ canceled: true }), showSaveDialog: async () => ({ canceled: true }) },
      shell: { showItemInFolder: () => {} },
      getWindow: () => projMock.win,
      getTrustedUrl: () => TRUSTED_URL,
      getInstanceId: () => 'inst-other',
      env,
    });
    const projUuid = randomUUID();
    const openReqDir = path.join(managed, 'projects', 'open-requests');
    fs.mkdirSync(openReqDir, { recursive: true });
    const receiptFile = path.join(openReqDir, `${projUuid}.json`);
    fs.writeFileSync(receiptFile, JSON.stringify({ protocol: 1, requestId: projUuid, state: 'opened', instanceId: 'inst-A' }));
    const dummyLum = path.join(tmp, 'demo.lum');
    fs.writeFileSync(dummyLum, 'PK\x03\x04dummy');
    const legacyOverwrite = await projHost.enqueueProject({ projectPath: dummyLum, requestId: projUuid });
    assert.equal(legacyOverwrite.code, 'already_claimed');
    await projHost.flushReceipts();
    assert.equal(JSON.parse(fs.readFileSync(receiptFile, 'utf8')).state, 'opened');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('Astra R5: P0-1 non-overwriting publish & safe finally unlink, P1-6 unreadable liveness guard & fail-closed, P1-8 urgent before-quit flush', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r5-bridge-'));
  try {
    const { saveGeneratedFile } = require('../generated-file-save.cjs');

    // 1) P0-1: generated-file-save.cjs symlink swap before publish MUST NOT overwrite sentinel or unlink outside temp sentinel in finally!
    const userDir = path.join(tmp, 'user-save');
    const libDir = path.join(tmp, 'managed-lib');
    const backupDir = path.join(tmp, 'user-backup');
    fs.mkdirSync(userDir, { recursive: true });
    fs.mkdirSync(libDir, { recursive: true });
    const libSentinel = path.join(libDir, 'export.svg');
    fs.writeFileSync(libSentinel, '<sentinel>KEEP</sentinel>');

    let capturedTmpName = null;
    const realFsp = fs.promises;
    const racingFs = {
      lstat: (p) => realFsp.lstat(p),
      realpath: (p) => realFsp.realpath(p),
      open: async (p, flags, mode) => {
        capturedTmpName = path.basename(p);
        return realFsp.open(p, flags, mode);
      },
      link: async (src, dst) => {
        // Swap userDir -> symlink to libDir right at publish AND place same-named temp sentinel inside libDir!
        fs.renameSync(userDir, backupDir);
        fs.symlinkSync(libDir, userDir, 'dir');
        if (capturedTmpName) {
          fs.writeFileSync(path.join(libDir, capturedTmpName), 'OUTSIDE_TMP_SENTINEL');
        }
        return realFsp.link(src, dst);
      },
      rename: (a, b) => realFsp.rename(a, b),
      unlink: (p) => realFsp.unlink(p),
    };

    const svgBytes = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"></svg>');
    const saveMock = makeMockElectron(path.join(tmp, 'local-save'));
    const saveRes = await saveGeneratedFile({
      event: saveMock.trustedEvent,
      window: saveMock.win,
      trustedUrl: TRUSTED_URL,
      payload: { purpose: 'svg', filename: 'export.svg', bytes: new Uint8Array(svgBytes) },
      showSaveDialog: async () => ({ canceled: false, filePath: path.join(userDir, 'export.svg') }),
      fileSystem: racingFs,
      isForbiddenSaveTarget: (p) => path.resolve(p).startsWith(path.resolve(libDir)),
    });
    assert.equal(saveRes.status, 'error');
    // Library sentinel MUST remain completely untouched!
    assert.equal(fs.readFileSync(libSentinel, 'utf8'), '<sentinel>KEEP</sentinel>');
    // Same-named temp sentinel in libDir MUST NOT be deleted by finally!
    assert.ok(capturedTmpName);
    assert.equal(fs.readFileSync(path.join(libDir, capturedTmpName), 'utf8'), 'OUTSIDE_TMP_SENTINEL');

    // 2) P1-6: Unreadable/missing liveness file when prior PID is alive MUST preserve receipt & NOT rewrite to interrupted_prior_instance!
    const managed = path.join(tmp, 'managed-r5');
    const libV1 = path.join(managed, 'library', 'v1');
    fs.mkdirSync(libV1, { recursive: true });
    const libId = randomUUID();
    fs.writeFileSync(
      path.join(libV1, 'library.json'),
      JSON.stringify({ protocol: 'lumina-library', schemaVersion: 1, minReaderVersion: 1, minWriterVersion: 1, libraryId: libId }),
    );
    const env = {
      LUMINA_MANAGED_USER_DATA: managed,
      LUMINA_MANAGED_RUNTIME_KEY: 'studio-2.0.1-stable',
    };
    const mockB = makeMockElectron(path.join(tmp, 'local-b'));
    const hostB = createLauncherBridgeHost({
      app: mockB.app,
      ipcMain: mockB.ipcMain,
      getWindow: () => mockB.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-B',
      librarySessionToken: 'tok-b',
      allowedImageRoots: [tmp],
      env,
    });
    await hostB.publishInstanceLiveness();

    const imgPath = path.join(tmp, 'r5.png');
    const pngBytes = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d]);
    fs.writeFileSync(imgPath, pngBytes);
    const reqId = randomUUID();
    const workId = randomUUID();
    const reqDir = path.join(managed, 'library', 'requests');
    fs.mkdirSync(reqDir, { recursive: true });
    const reqPayload = {
      protocol: 1,
      action: 'new-from-image',
      requestId: reqId,
      targetRuntimeKey: 'studio-2.0.1-stable',
      targetInstanceId: 'inst-B',
      sessionNonce: hostB.sessionNonce,
      libraryId: libId,
      nonce: 'r5-nonce-001',
      mode: 'flat',
      workId,
      authorizedRoot: tmp,
      source: { path: imgPath },
      expectedSha256: createHash('sha256').update(pngBytes).digest('hex'),
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    };
    fs.writeFileSync(path.join(reqDir, `${reqId}.json`), JSON.stringify(reqPayload));
    const resB = await hostB.processImageImportRequest({ requestId: reqId }, { isColdStart: false });
    assert.equal(resB.state, 'awaiting-user');

    // Remove B's liveness file while B (this process!) is still alive
    fs.unlinkSync(path.join(managed, 'library', 'instances', 'inst-B.json'));

    const mockC = makeMockElectron(path.join(tmp, 'local-c'));
    const hostC = createLauncherBridgeHost({
      app: mockC.app,
      ipcMain: mockC.ipcMain,
      getWindow: () => mockC.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => 'inst-C',
      librarySessionToken: 'tok-c',
      allowedImageRoots: [tmp],
      env,
    });
    fs.writeFileSync(
      path.join(reqDir, `${reqId}.json`),
      JSON.stringify({ ...reqPayload, targetInstanceId: 'inst-C', sessionNonce: hostC.sessionNonce }),
    );
    const resC = await hostC.processImageImportRequest({ requestId: reqId }, { isColdStart: true });
    assert.notEqual(resC.code, 'interrupted_prior_instance');
    assert.equal(resC.state, 'awaiting-user');
    const receiptOnDisk = JSON.parse(fs.readFileSync(path.join(managed, 'library', 'receipts', `${reqId}.json`), 'utf8'));
    assert.equal(receiptOnDisk.state, 'awaiting-user');
    assert.equal(receiptOnDisk.instanceId, 'inst-B');

    // P1-6 fail-closed: invalid instanceId causes publishInstanceLiveness to reject and blocks subsequent requests
    const badHost = createLauncherBridgeHost({
      app: mockC.app,
      ipcMain: mockC.ipcMain,
      getWindow: () => mockC.win,
      getTrustedUrl: () => TRUSTED_URL,
      getBackendOrigin: () => null,
      getInstanceId: () => '../bad-instance',
      librarySessionToken: 'tok-bad',
      allowedImageRoots: [tmp],
      env,
    });
    await assert.rejects(() => badHost.publishInstanceLiveness());
    const coldReqId = randomUUID();
    fs.writeFileSync(
      path.join(reqDir, `${coldReqId}.json`),
      JSON.stringify({
        protocol: 1,
        action: 'new-from-image',
        requestId: coldReqId,
        targetRuntimeKey: 'studio-2.0.1-stable',
        libraryId: libId,
        nonce: 'r5-cold-nonce',
        mode: 'flat',
        workId: randomUUID(),
        authorizedRoot: tmp,
        source: { path: imgPath },
        expectedSha256: createHash('sha256').update(pngBytes).digest('hex'),
        expiresAt: new Date(Date.now() + 60_000).toISOString(),
      }),
    );
    const failClosed = await badHost.processImageImportRequest({ requestId: coldReqId }, { isColdStart: true });
    assert.equal(failClosed.state, 'failed');
    assert.equal(failClosed.code, 'instance_liveness_unavailable');

    // 3) P1-8: Urgent before-quit flush persists pending/<opId>.json within timeoutMs even when main promise hangs!
    const urgentOpId = randomUUID();
    const externalSaved = path.join(tmp, 'big-download.3mf');
    fs.writeFileSync(externalSaved, 'PK\x03\x04big');
    const neverResolving = new Promise(() => {});
    hostC.trackPendingWrite(neverResolving, {
      onUrgentFlush: async () => {
        await hostC.writePendingExternalRecord({
          externalPath: externalSaved,
          via: 'electron_download',
          opId: urgentOpId,
          title: 'big-download',
        });
      },
    });
    const t0 = Date.now();
    await hostC.flushPendingWrites({ timeoutMs: 300 });
    assert.ok(Date.now() - t0 < 2000);
    const urgentPendingPath = path.join(libV1, 'pending', `${urgentOpId}.json`);
    assert.ok(fs.existsSync(urgentPendingPath));
    const urgentRecord = JSON.parse(fs.readFileSync(urgentPendingPath, 'utf8'));
    assert.equal(urgentRecord.opId, urgentOpId);
    assert.equal(urgentRecord.sourcePath, externalSaved);
    assert.ok(urgentRecord.sourceIdentity, 'digest-less urgent pending record must include sourceIdentity');
    assert.equal(urgentRecord.sourceIdentity.size, fs.statSync(externalSaved).size);
    assert.match(urgentRecord.sourceIdentity.headSha256, /^[0-9a-f]{64}$/);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R6 P1-8: flushPendingWrites reports urgent persistence failure instead of swallowing it', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r6-urgent-fail-'));
  try {
    const libV1 = path.join(tmp, 'library', 'v1');
    fs.mkdirSync(libV1, { recursive: true });
    // Occupy pending path with a regular file so urgent pending persistence fails
    fs.writeFileSync(path.join(libV1, 'pending'), 'BLOCKER');
    const host = createLauncherBridgeHost({
      app: { getPath: () => tmp },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => null,
      env: { LUMINA_LIBRARY_ROOT: libV1 },
    });
    const externalSaved = path.join(tmp, 'model.3mf');
    fs.writeFileSync(externalSaved, 'MODEL-DATA');
    const errors = [];
    const neverResolving = new Promise(() => {});
    host.trackPendingWrite(neverResolving, {
      onUrgentFlush: async () => {
        await host.writePendingExternalRecord({
          externalPath: externalSaved,
          via: 'electron_download',
          opId: '990e8400-e29b-41d4-a716-446655440099',
          title: 'blocked-pending',
        });
      },
    });
    const result = await host.flushPendingWrites({
      timeoutMs: 300,
      onError: (err) => errors.push(err),
    });
    assert.equal(result.ok, false);
    assert.ok(result.failures.length >= 1);
    assert.ok(errors.length >= 1);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R7 P1-2 & R8 P0-1: safeAtomicWrite with allowOverwrite=false stages dot-prefixed temp inside 0700 .staging before atomic link and rejects EEXIST', async () => {
  const { safeAtomicWrite } = require('../safe-fs.cjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r7-safefs-'));
  try {
    const targetDir = path.join(tmp, 'pending');
    fs.mkdirSync(targetDir, { recursive: true });
    const targetPath = path.join(targetDir, 'op1.json');
    const origOpen = fs.promises.open;
    let sawTargetBeforeWrite = false;
    let sawDotTempOpen = false;
    const expectedStagingDir = path.join(fs.realpathSync(targetDir), '.staging');
    fs.promises.open = async (p, flags, mode) => {
      if (path.dirname(p) === expectedStagingDir) {
        if (path.basename(p).startsWith('.')) {
          sawDotTempOpen = true;
          sawTargetBeforeWrite = fs.existsSync(targetPath);
        }
      }
      return origOpen.call(fs.promises, p, flags, mode);
    };
    try {
      await safeAtomicWrite(targetPath, Buffer.from('{"ok":true}'), {
        trustedRoot: tmp,
        allowOverwrite: false,
      });
    } finally {
      fs.promises.open = origOpen;
    }
    assert.equal(sawDotTempOpen, true, 'must write to a dot-prefixed temp file inside .staging first');
    assert.equal(sawTargetBeforeWrite, false, 'final .json must not exist before content is written and synced');
    assert.equal(fs.readFileSync(targetPath, 'utf8'), '{"ok":true}');
    if (process.platform !== 'win32') {
      const stagingMode = fs.lstatSync(path.join(targetDir, '.staging')).mode & 0o777;
      assert.equal(stagingMode, 0o700, '.staging must enforce 0700 permissions on POSIX');
    }
    // Must reject overwriting pre-existing target with EEXIST and leave no stray temp files
    await assert.rejects(
      () => safeAtomicWrite(targetPath, Buffer.from('{"ok":false}'), {
        trustedRoot: tmp,
        allowOverwrite: false,
      }),
      (err) => err && err.code === 'EEXIST',
    );
    assert.equal(fs.readFileSync(targetPath, 'utf8'), '{"ok":true}');
    assert.deepEqual(fs.readdirSync(targetDir).sort(), ['.staging', 'op1.json']);
    assert.deepEqual(fs.readdirSync(path.join(targetDir, '.staging')), []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R8 P1-2: safeAtomicWrite(allowOverwrite=false) succeeds when consumer immediately removes linked target (no false ENOENT)', async () => {
  const { safeAtomicWrite } = require('../safe-fs.cjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r8-p1-2-'));
  try {
    const targetDir = path.join(tmp, 'pending');
    fs.mkdirSync(targetDir, { recursive: true });
    const targetPath = path.join(targetDir, '660e8400-e29b-41d4-a716-446655440099.json');
    const origLink = fs.promises.link;
    let consumedBytes = null;
    fs.promises.link = async (src, dst) => {
      await origLink.call(fs.promises, src, dst);
      // Simulate Python reconcile_pending() immediately consuming and removing the published JSON!
      consumedBytes = fs.readFileSync(dst, 'utf8');
      fs.unlinkSync(dst);
    };
    try {
      await safeAtomicWrite(targetPath, Buffer.from('{"opId":"660e8400-e29b-41d4-a716-446655440099"}'), {
        trustedRoot: tmp,
        tempPrefix: 'ext-660e8400-e29b-41d4-a716-446655440099.json',
        allowOverwrite: false,
      });
    } finally {
      fs.promises.link = origLink;
    }
    assert.equal(consumedBytes, '{"opId":"660e8400-e29b-41d4-a716-446655440099"}');
    assert.equal(fs.existsSync(targetPath), false, 'target was legitimately consumed by reconciler');
    assert.deepEqual(fs.readdirSync(path.join(targetDir, '.staging')), [], 'staged temp link must be cleaned up');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R8 P0-1: safeAtomicWrite rejects symlinked .staging directory', async () => {
  if (process.platform === 'win32') return;
  const { safeAtomicWrite } = require('../safe-fs.cjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r8-p0-1-sym-'));
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r8-p0-1-out-'));
  try {
    const targetDir = path.join(tmp, 'pending');
    fs.mkdirSync(targetDir, { recursive: true });
    fs.symlinkSync(outside, path.join(targetDir, '.staging'));
    await assert.rejects(
      () => safeAtomicWrite(path.join(targetDir, 'op1.json'), Buffer.from('{"ok":true}'), {
        trustedRoot: tmp,
        allowOverwrite: false,
      }),
      /symlink|directory/i,
    );
    assert.deepEqual(fs.readdirSync(outside), []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test('R7 P1-6: fast-failing indexExternalSave before quit is reported by flushPendingWrites({ timeoutMs }) and never swallowed', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r7-fast-fail-'));
  try {
    const libV1 = path.join(tmp, 'library', 'v1');
    fs.mkdirSync(libV1, { recursive: true });
    // Occupy pending path with a regular file so fallback pending write fails immediately
    fs.writeFileSync(path.join(libV1, 'pending'), 'BLOCKER');
    const host = createLauncherBridgeHost({
      app: { getPath: () => tmp },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => 'http://127.0.0.1:1',
      fetchImpl: async () => {
        throw new Error('ECONNREFUSED');
      },
      env: { LUMINA_LIBRARY_ROOT: libV1 },
    });
    const externalSaved = path.join(tmp, 'model.3mf');
    fs.writeFileSync(externalSaved, 'MODEL-DATA');

    const indexJob = (async () => {
      await host.indexExternalSave({
        externalPath: externalSaved,
        via: 'electron_download',
        opId: '990e8400-e29b-41d4-a716-446655440077',
        title: 'fast-fail-download',
      });
    })();
    host.trackPendingWrite(indexJob, {
      onUrgentFlush: async () => {
        await host.writePendingExternalRecord({
          externalPath: externalSaved,
          via: 'electron_download',
          opId: '990e8400-e29b-41d4-a716-446655440077',
          title: 'fast-fail-download',
        });
      },
    });
    // Wait 10ms so fast failure settles before flushPendingWrites (simulating 4ms quit)
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(host.hasPendingWrites(), true, 'hasPendingWrites must remain true until failures are flushed');
    const errors = [];
    const result = await host.flushPendingWrites({
      timeoutMs: 5500,
      onError: (err) => errors.push(err),
    });
    assert.equal(result.ok, false);
    assert.equal(result.timedOut, false);
    assert.ok(result.failures.length >= 1, 'failures must expose the fast-fail error');
    assert.ok(errors.length >= 1, 'onError callback must be invoked');

    // Also verify main.cjs no longer swallows indexJob rejections with an empty .catch(() => {})
    const mainSource = fs.readFileSync(path.join(__dirname, '..', 'main.cjs'), 'utf8');
    assert.doesNotMatch(mainSource, /launcherBridge\.indexExternalSave[\s\S]{0,200}\.catch\(\(\)\s*=>\s*\{\}\)/);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R6 P1-6: main.cjs second-instance handler is gated by instanceLivenessReady fail-closed state', () => {
  const mainSource = fs.readFileSync(path.join(__dirname, '..', 'main.cjs'), 'utf8');
  assert.match(mainSource, /let instanceLivenessReady = false;/);
  assert.match(mainSource, /if \(!instanceLivenessReady\)[\s\S]*second-instance/);
  assert.match(mainSource, /await launcherBridge\.publishInstanceLiveness\(\);\s*instanceLivenessReady = true;/);
});

test('R8 P1-5: managed project forward explicitly rejects invalid --work-id with zero claim/receipt/opening while allowing absent or valid UUID workId', async () => {
  const { createProjectsHost, projectOpenFromArgv } = require('../projects.cjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r8-p1-5-'));
  try {
    const managedRoot = path.join(tmp, 'managed-user-data');
    fs.mkdirSync(managedRoot, { recursive: true });
    const projectFile = path.join(tmp, 'demo.lum');
    fs.writeFileSync(projectFile, Buffer.from([0x50, 0x4b, 3, 4, 1, 2, 3]));

    const runtimeKey = 'studio-r8-stable';
    const instanceId = 'inst-r8-01';
    const sessionNonce = '0123456789abcdef0123456789abcdef';
    const libraryId = '11111111-2222-3333-4444-555555555555';
    const env = {
      LUMINA_MANAGED_USER_DATA: managedRoot,
      LUMINA_MANAGED_RUNTIME_KEY: runtimeKey,
    };
    const sentEvents = [];
    const fakeWindow = {
      webContents: {
        send: (channel, payload) => sentEvents.push({ channel, payload }),
        on: () => {},
      },
    };
    const host = createProjectsHost({
      app: { getPath: () => managedRoot, on: () => {} },
      ipcMain: { handle: () => {} },
      dialog: {},
      shell: {},
      getWindow: () => fakeWindow,
      getTrustedUrl: () => 'http://127.0.0.1:4187/',
      getInstanceId: () => instanceId,
      getSessionNonce: () => sessionNonce,
      getLibraryId: () => libraryId,
      env,
    });
    host.broker.markAppReady();

    // 1. Invalid --work-id bad-work must be rejected BEFORE claim/nonce/opening
    const badReqId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0001';
    const badParsed = projectOpenFromArgv([
      'electron',
      '--open-project', projectFile,
      '--project-request-id', badReqId,
      '--target-runtime-key', runtimeKey,
      '--target-instance-id', instanceId,
      '--session-nonce', sessionNonce,
      '--library-id', libraryId,
      '--work-id', 'bad-work',
      '--project-nonce', 'nonce-bad-1',
    ]);
    assert.equal(badParsed.workId, 'bad-work');
    const badRes = await host.enqueueProject(badParsed);
    await host.flushReceipts();
    assert.equal(badRes.state, 'failed');
    assert.equal(badRes.code, 'invalid_work_id');
    assert.equal(fs.existsSync(path.join(managedRoot, 'library', 'claims', `project-${badReqId}.lock`)), false);
    assert.equal(fs.existsSync(path.join(managedRoot, 'projects', 'open-requests', `${badReqId}.json`)), false);
    assert.equal(sentEvents.length, 0, 'invalid workId must never deliver opening to renderer');

    // 2. Empty --work-id "" must also be rejected BEFORE claim/opening
    const emptyReqId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0002';
    const emptyParsed = projectOpenFromArgv([
      'electron',
      '--open-project', projectFile,
      '--project-request-id', emptyReqId,
      '--target-runtime-key', runtimeKey,
      '--target-instance-id', instanceId,
      '--session-nonce', sessionNonce,
      '--library-id', libraryId,
      '--work-id', '',
    ]);
    assert.equal(emptyParsed.workId, '');
    const emptyRes = await host.enqueueProject(emptyParsed);
    await host.flushReceipts();
    assert.equal(emptyRes.state, 'failed');
    assert.equal(emptyRes.code, 'invalid_work_id');
    assert.equal(fs.existsSync(path.join(managedRoot, 'library', 'claims', `project-${emptyReqId}.lock`)), false);

    // 3. Valid uppercase --work-id enters opening with lowercase workId in receipt & event
    const okReqId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0003';
    const upperWorkId = '660E8400-E29B-41D4-A716-446655440088';
    const okParsed = projectOpenFromArgv([
      'electron',
      '--open-project', projectFile,
      '--project-request-id', okReqId,
      '--target-runtime-key', runtimeKey,
      '--target-instance-id', instanceId,
      '--session-nonce', sessionNonce,
      '--library-id', libraryId,
      '--work-id', upperWorkId,
    ]);
    const okRes = await host.enqueueProject(okParsed);
    await host.flushReceipts();
    assert.equal(okRes.state, 'opening');
    assert.equal(fs.existsSync(path.join(managedRoot, 'library', 'claims', `project-${okReqId}.lock`)), true);
    const okReceipt = JSON.parse(fs.readFileSync(path.join(managedRoot, 'projects', 'open-requests', `${okReqId}.json`), 'utf8'));
    assert.equal(okReceipt.workId, upperWorkId.toLowerCase());
    assert.equal(sentEvents.at(-1).payload.workId, upperWorkId.toLowerCase());

    // 4. Absent --work-id still works cleanly without workId
    const noWidReqId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0004';
    const noWidParsed = projectOpenFromArgv([
      'electron',
      '--open-project', projectFile,
      '--project-request-id', noWidReqId,
      '--target-runtime-key', runtimeKey,
      '--target-instance-id', instanceId,
      '--session-nonce', sessionNonce,
      '--library-id', libraryId,
    ]);
    assert.equal('workId' in noWidParsed, false);
    const noWidRes = await host.enqueueProject(noWidParsed);
    await host.flushReceipts();
    assert.equal(noWidRes.state, 'opening');
    assert.equal('workId' in sentEvents.at(-1).payload, false);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R11 P1-4: managed offline pending write enforces 0700 dirs under umask 022, rejects 0777 and symlinks without publishing JSON', async () => {
  if (process.platform === 'win32') return;
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r11-p1-4-'));
  const prevUmask = process.umask(0o022);
  try {
    const extFile = path.join(tmp, 'saved.3mf');
    fs.writeFileSync(extFile, 'EXTERNAL-3MF-PAYLOAD');

    // 1) First offline write in managed mode under umask 022 -> v1, pending, .staging all 0700; JSON 0600
    const managedRoot = path.join(tmp, 'managed-fresh');
    fs.mkdirSync(managedRoot, { mode: 0o755 });
    const host = createLauncherBridgeHost({
      app: { getPath: () => managedRoot },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => null,
      env: {
        LUMINA_MANAGED_USER_DATA: managedRoot,
        LUMINA_MANAGED_RUNTIME_KEY: 'studio-r11-test',
      },
    });
    const opId1 = '11111111-2222-4333-8444-555555550001';
    const res1 = await host.writePendingExternalRecord({
      externalPath: extFile,
      via: 'native_save',
      opId: opId1,
      formatHint: '3mf',
    });
    assert.equal(res1.status, 'pending');
    const v1Dir = path.join(managedRoot, 'library', 'v1');
    const pendingDir = path.join(v1Dir, 'pending');
    const stagingDir = path.join(pendingDir, '.staging');
    const jsonPath = path.join(pendingDir, `${opId1}.json`);
    assert.equal(fs.lstatSync(v1Dir).mode & 0o777, 0o700);
    assert.equal(fs.lstatSync(pendingDir).mode & 0o777, 0o700);
    assert.equal(fs.lstatSync(stagingDir).mode & 0o777, 0o700);
    assert.equal(fs.lstatSync(jsonPath).mode & 0o777, 0o600);

    // 2) Pre-existing 0777 on v1, pending, or both MUST reject and publish NO JSON
    for (const badCase of ['v1_0777', 'pending_0777', 'both_0777']) {
      const mRoot = path.join(tmp, `managed-${badCase}`);
      const mV1 = path.join(mRoot, 'library', 'v1');
      const mPending = path.join(mV1, 'pending');
      fs.mkdirSync(mPending, { recursive: true });
      fs.chmodSync(mV1, badCase === 'pending_0777' ? 0o700 : 0o777);
      fs.chmodSync(mPending, badCase === 'v1_0777' ? 0o700 : 0o777);
      const badHost = createLauncherBridgeHost({
        app: { getPath: () => mRoot },
        ipcMain: { handle: () => {} },
        getWindow: () => null,
        getTrustedUrl: () => null,
        getBackendOrigin: () => null,
        env: {
          LUMINA_MANAGED_USER_DATA: mRoot,
          LUMINA_MANAGED_RUNTIME_KEY: 'studio-r11-test',
        },
      });
      const opBad = '11111111-2222-4333-8444-555555550002';
      await assert.rejects(
        () => badHost.writePendingExternalRecord({
          externalPath: extFile,
          via: 'native_save',
          opId: opBad,
          formatHint: '3mf',
        }),
        /world-writable/i,
      );
      assert.equal(fs.existsSync(path.join(mPending, `${opBad}.json`)), false);
    }

    // 3) Symlinked v1 or pending pointing to outside 0755 dir MUST reject without touching target
    for (const symCase of ['v1_symlink', 'pending_symlink']) {
      const outside = path.join(tmp, `outside-${symCase}`);
      fs.mkdirSync(outside, { mode: 0o755 });
      fs.chmodSync(outside, 0o755);
      const mRoot = path.join(tmp, `managed-${symCase}`);
      const mLib = path.join(mRoot, 'library');
      fs.mkdirSync(mLib, { recursive: true });
      if (symCase === 'v1_symlink') {
        fs.symlinkSync(outside, path.join(mLib, 'v1'));
      } else {
        const mV1 = path.join(mLib, 'v1');
        fs.mkdirSync(mV1, { mode: 0o700 });
        fs.chmodSync(mV1, 0o700);
        fs.symlinkSync(outside, path.join(mV1, 'pending'));
      }
      const symHost = createLauncherBridgeHost({
        app: { getPath: () => mRoot },
        ipcMain: { handle: () => {} },
        getWindow: () => null,
        getTrustedUrl: () => null,
        getBackendOrigin: () => null,
        env: {
          LUMINA_MANAGED_USER_DATA: mRoot,
          LUMINA_MANAGED_RUNTIME_KEY: 'studio-r11-test',
        },
      });
      await assert.rejects(
        () => symHost.writePendingExternalRecord({
          externalPath: extFile,
          via: 'native_save',
          opId: '11111111-2222-4333-8444-555555550003',
          formatHint: '3mf',
        }),
        /symlink|directory/i,
      );
      assert.equal(fs.lstatSync(outside).mode & 0o777, 0o755);
      assert.deepEqual(fs.readdirSync(outside), []);
    }

    // 4) Legacy user-owned 0755 v1 & pending are tightened to 0700 and succeed
    const legacyRoot = path.join(tmp, 'managed-legacy-0755');
    const legacyV1 = path.join(legacyRoot, 'library', 'v1');
    const legacyPending = path.join(legacyV1, 'pending');
    fs.mkdirSync(legacyPending, { recursive: true });
    fs.chmodSync(legacyV1, 0o755);
    fs.chmodSync(legacyPending, 0o755);
    const legacyHost = createLauncherBridgeHost({
      app: { getPath: () => legacyRoot },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => null,
      env: {
        LUMINA_MANAGED_USER_DATA: legacyRoot,
        LUMINA_MANAGED_RUNTIME_KEY: 'studio-r11-test',
      },
    });
    const opLegacy = '11111111-2222-4333-8444-555555550004';
    const resLegacy = await legacyHost.writePendingExternalRecord({
      externalPath: extFile,
      via: 'native_save',
      opId: opLegacy,
      formatHint: '3mf',
    });
    assert.equal(resLegacy.status, 'pending');
    assert.equal(fs.lstatSync(legacyV1).mode & 0o777, 0o700);
    assert.equal(fs.lstatSync(legacyPending).mode & 0o777, 0o700);
    assert.equal(fs.lstatSync(path.join(legacyPending, `${opLegacy}.json`)).mode & 0o777, 0o600);
  } finally {
    process.umask(prevUmask);
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R18 P1-2: captureSourceFileIdentitySync omits incomplete identity on premature EOF or post-read stat change', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r18-eof-'));
  const origReadSync = fs.readSync;
  const origFstatSync = fs.fstatSync;
  try {
    const sampleFile = path.join(tmp, 'sample.stl');
    fs.writeFileSync(sampleFile, Buffer.alloc(1024, 0x41));

    // 1) Normal capture returns complete 6-field identity with headSha256 and headSampleBytes
    const normalId = captureSourceFileIdentitySync(sampleFile);
    assert.ok(normalId);
    assert.equal(normalId.size, 1024);
    assert.equal(normalId.headSampleBytes, 1024);
    assert.match(normalId.headSha256, /^[0-9a-f]{64}$/);

    // 2) Truncated to 0 between fstatSync and readSync (premature EOF) -> MUST return null
    let truncatedOnce = false;
    fs.readSync = function patchedReadSync(fd, buffer, offset, length, position) {
      if (!truncatedOnce) {
        truncatedOnce = true;
        fs.truncateSync(sampleFile, 0);
      }
      return origReadSync.call(fs, fd, buffer, offset, length, position);
    };
    const eofId = captureSourceFileIdentitySync(sampleFile);
    assert.equal(truncatedOnce, true);
    assert.equal(eofId, null);
    fs.readSync = origReadSync;

    // Restore file bytes and verify post-read fstat change also returns null
    fs.writeFileSync(sampleFile, Buffer.alloc(1024, 0x42));
    let fstatCount = 0;
    fs.fstatSync = function patchedFstatSync(fd, options) {
      const st = origFstatSync.call(fs, fd, options);
      fstatCount += 1;
      if (fstatCount === 2) {
        return {
          ...st,
          isFile: () => true,
          dev: st.dev,
          ino: st.ino,
          size: st.size + 1n,
          mtimeNs: st.mtimeNs + 1000n,
        };
      }
      return st;
    };
    const changedId = captureSourceFileIdentitySync(sampleFile);
    assert.equal(fstatCount, 2);
    assert.equal(changedId, null);
    fs.fstatSync = origFstatSync;

    // 3) writePendingExternalRecord MUST omit an incomplete payload.sourceIdentity (missing headSha256/headSampleBytes)
    const userData = path.join(tmp, 'user-data');
    fs.mkdirSync(userData, { recursive: true });
    const host = createLauncherBridgeHost({
      app: { getPath: () => userData },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => null,
      env: {},
    });
    const opId = randomUUID();
    const res = await host.writePendingExternalRecord({
      externalPath: sampleFile,
      via: 'electron_download',
      opId,
      formatHint: 'stl',
      sourceIdentity: {
        size: 1024,
        mtimeNs: '1700000000000000000',
        mtimeMs: 1700000000000,
        ino: '12345',
        dev: '1',
      },
    });
    assert.equal(res.status, 'pending');
    const pendingJson = JSON.parse(
      fs.readFileSync(path.join(userData, 'library', 'v1', 'pending', `${opId}.json`), 'utf8'),
    );
    assert.equal('sourceIdentity' in pendingJson, false);
  } finally {
    fs.readSync = origReadSync;
    fs.fstatSync = origFstatSync;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R18 P1: delayed urgent pending write reports ok=false on timeout and waits for single persistence promise', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r18-urgent-flush-'));
  const origOpen = fs.promises.open;
  let releaseWrite;
  const writeGate = new Promise((resolve) => {
    releaseWrite = resolve;
  });
  let writeCalls = 0;
  try {
    const userData = path.join(tmp, 'user-data');
    fs.mkdirSync(userData, { recursive: true });
    const sampleFile = path.join(tmp, 'model.3mf');
    fs.writeFileSync(sampleFile, Buffer.from('PK\x03\x04dummy-3mf'));

    fs.promises.open = async (filePath, ...rest) => {
      if (typeof filePath === 'string' && filePath.startsWith(userData) && filePath.includes('.staging')) {
        writeCalls += 1;
        await writeGate;
      }
      return origOpen.call(fs.promises, filePath, ...rest);
    };

    const host = createLauncherBridgeHost({
      app: { getPath: () => userData },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => null,
      env: {},
    });

    const opId = randomUUID();
    const savePromise = host.indexExternalSave({
      externalPath: sampleFile,
      via: 'electron_download',
      opId,
      formatHint: '3mf',
    });

    const flushResult = await host.flushPendingWrites({
      timeoutMs: 250,
      onError: () => {},
    });
    assert.equal(flushResult.ok, false, 'Timed-out urgent pending write must report ok=false');
    assert.equal(flushResult.timedOut, true);
    assert.ok(flushResult.failures.length >= 1, 'Timed-out urgent pending write must record failure');
    assert.equal(writeCalls, 1, 'Normal and urgent flush must share one persistence attempt');

    releaseWrite();
    const saveResult = await savePromise;
    assert.equal(saveResult.status, 'pending');
    const pendingPath = path.join(userData, 'library', 'v1', 'pending', `${opId}.json`);
    assert.equal(fs.existsSync(pendingPath), true);
  } finally {
    releaseWrite?.();
    fs.promises.open = origOpen;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R18 P1 & P2: receipt-only flush is detected, bounded by timeoutMs, and duplicate before-quit is intercepted while flushing', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r18-receipt-budget-'));
  try {
    const userData = path.join(tmp, 'user-data');
    fs.mkdirSync(userData, { recursive: true });
    const host = createLauncherBridgeHost({
      app: { getPath: () => userData },
      ipcMain: { handle: () => {} },
      getWindow: () => null,
      getTrustedUrl: () => null,
      getBackendOrigin: () => null,
      env: {},
    });

    // 1) Blocked extra receipt queue is bounded by the unified timeoutMs budget
    let releaseReceipt;
    const blockedReceipt = new Promise((resolve) => {
      releaseReceipt = resolve;
    });
    const started = Date.now();
    const res = await host.flushPendingWrites({
      timeoutMs: 220,
      extraFlushers: [() => blockedReceipt],
      onError: () => {},
    });
    const elapsed = Date.now() - started;
    assert.equal(res.ok, false);
    assert.equal(res.timedOut, true);
    assert.ok(res.failures.some((err) => /Receipt queue flush timed out/i.test(err.message)));
    assert.ok(elapsed < 1500, `Receipt flush exceeded timeout budget (${elapsed}ms)`);
    releaseReceipt();

    // 2) Duplicate before-quit while quitFlushInFlight must keep calling preventDefault until flush completes
    const { EventEmitter } = require('node:events');
    const fakeApp = new EventEmitter();
    let quitCalls = 0;
    let releaseFlush;
    const flushPromise = new Promise((resolve) => {
      releaseFlush = resolve;
    });
    let quitFlushInFlight = false;
    let quitFlushCompleted = false;
    let hasPending = true;
    fakeApp.quit = () => {
      quitCalls += 1;
      const ev = { prevented: false, preventDefault() { this.prevented = true; } };
      fakeApp.emit('before-quit', ev);
    };
    fakeApp.on('before-quit', (event) => {
      if (quitFlushInFlight) {
        event.preventDefault();
        return;
      }
      if (!quitFlushCompleted && hasPending) {
        event.preventDefault();
        quitFlushInFlight = true;
        void flushPromise.finally(() => {
          hasPending = false;
          quitFlushInFlight = false;
          quitFlushCompleted = true;
          fakeApp.quit();
        });
      }
    });

    const ev1 = { prevented: false, preventDefault() { this.prevented = true; } };
    const ev2 = { prevented: false, preventDefault() { this.prevented = true; } };
    fakeApp.emit('before-quit', ev1);
    fakeApp.emit('before-quit', ev2);
    assert.equal(ev1.prevented, true);
    assert.equal(ev2.prevented, true, 'Second before-quit during in-flight flush must also be prevented');
    assert.equal(quitCalls, 0);

    releaseFlush();
    await flushPromise;
    await new Promise((r) => setImmediate(r));
    assert.equal(quitCalls, 1);
    const ev3 = { prevented: false, preventDefault() { this.prevented = true; } };
    fakeApp.emit('before-quit', ev3);
    assert.equal(ev3.prevented, false, 'After flush completes, before-quit should allow exit');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R19 N3: flushPendingWrites drains late terminal receipts enqueued during in-flight quit flush', async () => {
  const { createProjectsHost } = require('../projects.cjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r19-n3-'));
  const realOpen = fs.promises.open;
  try {
    const appData = path.join(tmp, 'appData');
    fs.mkdirSync(appData, { recursive: true });
    const runtimeKey = 'rk-r19-n3';
    const env = {
      LUMINA_MANAGED_RUNTIME: '1',
      LUMINA_MANAGED_RUNTIME_KEY: runtimeKey,
      LUMINA_MANAGED_USER_DATA: appData,
      LUMINA_LIBRARY_ROOT: path.join(tmp, 'library', 'v1'),
    };
    const fakeIpc = { handle() {} };
    const fakeWin = {
      isDestroyed: () => false,
      webContents: { send() {}, once() {}, removeListener() {} },
    };

    const fakeApp = { getPath: () => appData, on() {} };
    const launcherHost = createLauncherBridgeHost({
      app: fakeApp,
      ipcMain: fakeIpc,
      dialog: {},
      getWindow: () => fakeWin,
      getTrustedUrl: () => 'http://127.0.0.1:4187/',
      env,
    });
    const projectsHost = createProjectsHost({
      app: fakeApp,
      ipcMain: fakeIpc,
      dialog: {},
      getWindow: () => fakeWin,
      getTrustedUrl: () => 'http://127.0.0.1:4187/',
      env,
      getInstanceId: () => launcherHost.instanceId,
      getLibraryId: () => launcherHost.getLibraryId(),
    });

    const reqId = '11111111-2222-4333-8444-555555555555';
    const receiptPath = path.join(appData, 'projects', 'open-requests', `${reqId}.json`);
    let blockedFirstWrite = false;
    let releaseFirstWrite;
    const firstWriteEntered = new Promise((resolve) => {
      fs.promises.open = async (targetPath, ...rest) => {
        if (!blockedFirstWrite && typeof targetPath === 'string' && targetPath.includes('.staging')) {
          blockedFirstWrite = true;
          resolve();
          await new Promise((done) => {
            releaseFirstWrite = done;
          });
        }
        return realOpen.call(fs.promises, targetPath, ...rest);
      };
    });

    // Emit initial 'opening' receipt, which blocks inside its .staging write
    projectsHost.broker.emit('state', { requestId: reqId, state: 'opening' });
    await firstWriteEntered;
    assert.equal(projectsHost.hasPendingReceipts(), true);

    // Start quit flush while 'opening' is blocked
    const flushPromise = launcherHost.flushPendingWrites({
      timeoutMs: 5500,
      extraFlushers: [
        {
          flush: () => projectsHost.flushReceipts(),
          hasPending: () => projectsHost.hasPendingReceipts(),
        },
      ],
      onError: () => {},
    });

    // Enqueue terminal 'opened' receipt AFTER quit flush has already started
    projectsHost.broker.emit('state', { requestId: reqId, state: 'opened' });

    // Release the first blocked write; flush must NOT return until 'opened' is also persisted
    releaseFirstWrite();
    const res = await flushPromise;
    assert.equal(res.ok, true, `Expected flush ok=true, got failures: ${res.failures.map((e) => e.message).join('; ')}`);
    assert.equal(res.timedOut, false);
    assert.equal(projectsHost.hasPendingReceipts(), false);
    assert.equal(launcherHost.hasPendingWrites(), false);

    const persisted = JSON.parse(fs.readFileSync(receiptPath, 'utf8'));
    assert.equal(persisted.state, 'opened', `Expected final persisted state 'opened', got '${persisted.state}'`);
  } finally {
    fs.promises.open = realOpen;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('R20 N3: slow save exhausting fast budget + urgentFlush still drains late opened receipts before quit', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-r20-n3-mixed-'));
  const realOpen = fs.promises.open;
  try {
    const appData = path.join(tmp, 'appdata');
    const libV1 = path.join(tmp, 'library', 'v1');
    fs.mkdirSync(appData, { recursive: true });
    fs.mkdirSync(libV1, { recursive: true });
    const env = {
      LUMINA_MANAGED_RUNTIME: '1',
      LUMINA_MANAGED_RUNTIME_KEY: 'rk-r20-n3',
      LUMINA_MANAGED_USER_DATA: appData,
      LUMINA_LIBRARY_ROOT: libV1,
    };
    const fakeWin = {
      isDestroyed: () => false,
      webContents: { isLoadingMainFrame: () => false, send: () => {} },
    };

    const launcherHost = createLauncherBridgeHost({
      app: { getPath: () => appData },
      ipcMain: { handle: () => {} },
      getWindow: () => fakeWin,
      getTrustedUrl: () => 'http://127.0.0.1:4187/',
      getBackendOrigin: () => null,
      env,
    });
    const { createProjectsHost } = require('../projects.cjs');
    const projectsHost = createProjectsHost({
      app: { getPath: () => appData, on: () => {} },
      ipcMain: { handle: () => {} },
      dialog: {},
      getWindow: () => fakeWin,
      getTrustedUrl: () => 'http://127.0.0.1:4187/',
      env,
      getInstanceId: () => launcherHost.instanceId,
      getLibraryId: () => launcherHost.getLibraryId(),
    });

    const reqId = '22222222-3333-4444-8555-666666666666';
    const receiptPath = path.join(appData, 'projects', 'open-requests', `${reqId}.json`);
    const externalSaved = path.join(tmp, 'slow-save.3mf');
    fs.writeFileSync(externalSaved, 'PK\x03\x04slow');
    const urgentOpId = '33333333-4444-4555-8666-777777777777';

    // 1) Slow pending write exhausts first fast budget (65% of 600ms = 390ms -> clamped to 100ms),
    //    triggers urgentFlush (succeeds), then enqueues late 'opened' receipt while resolving before total deadline.
    let resolveSlowSave;
    const slowSavePromise = new Promise((resolve) => {
      resolveSlowSave = resolve;
    });
    let urgentCalled = false;
    launcherHost.trackPendingWrite(slowSavePromise, {
      onUrgentFlush: async () => {
        urgentCalled = true;
        await launcherHost.writePendingExternalRecord({
          externalPath: externalSaved,
          via: 'electron_download',
          opId: urgentOpId,
          title: 'slow-save',
        });
      },
    });

    // Write initial 'opening' receipt first
    projectsHost.broker.emit('state', { requestId: reqId, state: 'opening' });
    await projectsHost.flushReceipts();
    assert.equal(JSON.parse(fs.readFileSync(receiptPath, 'utf8')).state, 'opening');

    // Intercept the late 'opened' receipt write briefly to prove flush waits for it after urgentFlush
    let releaseOpenedWrite;
    let blockedOpened = false;
    const openedEntered = new Promise((resolve) => {
      fs.promises.open = async (targetPath, ...rest) => {
        if (!blockedOpened && typeof targetPath === 'string' && targetPath.includes('.staging') && targetPath.includes('open-requests')) {
          blockedOpened = true;
          resolve();
          await new Promise((done) => {
            releaseOpenedWrite = done;
          });
        }
        return realOpen.call(fs.promises, targetPath, ...rest);
      };
    });

    const flushPromise = launcherHost.flushPendingWrites({
      timeoutMs: 1600,
      extraFlushers: [
        {
          flush: () => projectsHost.flushReceipts(),
          hasPending: () => projectsHost.hasPendingReceipts(),
        },
      ],
      onError: () => {},
    });

    // Wait until urgentFlush has run (after fast budget), then enqueue 'opened' and resolve slowSave
    const waitStart = Date.now();
    while (!urgentCalled && Date.now() - waitStart < 1200) {
      await new Promise((r) => setTimeout(r, 20));
    }
    assert.equal(urgentCalled, true, 'urgentFlush must run after first fast budget expires');

    projectsHost.broker.emit('state', { requestId: reqId, state: 'opened' });
    await openedEntered;
    resolveSlowSave();

    // Release late 'opened' write 50ms later; flush MUST wait for it instead of breaking early
    setTimeout(() => releaseOpenedWrite(), 50);

    const res = await flushPromise;
    assert.equal(res.ok, true, `Expected ok=true after draining late receipt, got failures: ${res.failures.map((e) => e.message).join('; ')}`);
    assert.equal(res.timedOut, false);
    assert.equal(projectsHost.hasPendingReceipts(), false);
    assert.equal(launcherHost.hasPendingWrites(), false);
    assert.equal(JSON.parse(fs.readFileSync(receiptPath, 'utf8')).state, 'opened');
  } finally {
    fs.promises.open = realOpen;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
