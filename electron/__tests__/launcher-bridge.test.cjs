const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');

const {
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

    const requestsDir = path.join(tmp, 'library', 'requests');
    const receiptsDir = path.join(tmp, 'library', 'receipts');
    fs.mkdirSync(requestsDir, { recursive: true });

    // 1) Wrong targetRuntimeKey must be rejected before reading the image
    const mismatchId = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${mismatchId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: mismatchId,
      targetRuntimeKey: 'studio-v1-other',
      targetInstanceId: 'inst-A',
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
    const mismatchReceipt = JSON.parse(fs.readFileSync(path.join(receiptsDir, `${mismatchId}.json`), 'utf8'));
    assert.equal(mismatchReceipt.state, 'failed');
    assert.equal(mismatchReceipt.code, 'target_instance_mismatch');

    // 2) Expired request rejected
    const expiredId = randomUUID();
    fs.writeFileSync(path.join(requestsDir, `${expiredId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: expiredId,
      targetRuntimeKey: 'studio-v2',
      targetInstanceId: 'inst-A',
      nonce: 'nonce-expired-1234',
      mode: 'flat',
      source: { path: imgPath },
      expectedSha256: sha256,
      expiresAt: new Date(Date.now() - 5_000).toISOString(),
    }));
    const expiredRes = await bridge.processImageImportRequest({ requestId: expiredId });
    assert.equal(expiredRes.state, 'failed');
    assert.equal(expiredRes.code, 'request_expired');

    // 3) Valid request queued before renderer ready -> awaiting-user -> ready -> opening -> opened
    const okId = randomUUID();
    const workId = 'work-cat-01';
    fs.writeFileSync(path.join(requestsDir, `${okId}.json`), JSON.stringify({
      protocol: 1,
      action: 'new-from-image',
      requestId: okId,
      targetRuntimeKey: 'studio-v2',
      targetInstanceId: 'inst-A',
      nonce: 'nonce-valid-123456',
      mode: 'flat',
      workId,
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
    const receipt = JSON.parse(fs.readFileSync(receiptPath, 'utf8'));
    assert.equal(receipt.state, 'failed');
    assert.equal(receipt.code, 'target_instance_mismatch');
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
    assert.equal(skipped.reason, 'inside_library_root');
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
