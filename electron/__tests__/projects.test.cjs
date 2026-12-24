const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { EventEmitter } = require('node:events');
const { createProjectsHost, atomicWrite } = require('../projects.cjs');

const bytes = new Uint8Array([0x50, 0x4b, 3, 4, 1, 2, 3]);
async function setup(t, managed = false) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-project-host-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const app = new EventEmitter();
  app.getPath = () => root;
  const handlers = new Map();
  const sent = [];
  const mainFrame = { url: 'file:///app/index.html' };
  const window = { isDestroyed: () => false, webContents: Object.assign(new EventEmitter(), { mainFrame, send: (...args) => sent.push(args) }) };
  const event = { sender: window.webContents, senderFrame: mainFrame };
  const dialog = { showSaveDialog: async () => ({ canceled: true }), showOpenDialog: async () => ({ canceled: true }) };
  const dialogDirectories = require('../dialog-directory-store.cjs').createDialogDirectoryStore(root);
  const host = createProjectsHost({ app, dialogDirectories, ipcMain: { handle: (name, handler) => handlers.set(name, handler) }, dialog, shell: { showItemInFolder() {} }, getWindow: () => window, getTrustedUrl: () => mainFrame.url, env: managed ? { LUMINA_MANAGED_USER_DATA: path.join(root, 'shared'), LUMINA_MANAGED_RUNTIME_KEY: 'test-runtime' } : {} });
  return { root, host, handlers, sent, event, dialog, call: (name, ...args) => handlers.get(name)(event, ...args) };
}

test('two files carrying the same project identity are distinct recent entries; Save uses the active path', async t => {
  const s = await setup(t);
  const metadata = { projectId: 'same-project', revisionId: 'r1', name: 'Artwork', workflowKinds: ['converter'] };
  s.dialog.showSaveDialog = async () => ({ filePath: path.join(s.root, 'a.lum') });
  const first = await s.call('projects-save', { bytes, metadata });
  s.dialog.showSaveDialog = async () => ({ filePath: path.join(s.root, 'b.lum') });
  const second = await s.call('projects-save', { bytes, metadata });
  assert.notEqual(first.entry.fileEntryId, second.entry.fileEntryId);
  assert.equal((await s.call('projects-catalog')).length, 2);
  s.dialog.showSaveDialog = () => assert.fail('Save must use the existing file capability');
  const changed = new Uint8Array([...bytes, 4, 5]);
  await s.call('projects-save', { bytes: changed, fileEntryId: first.entry.fileEntryId, metadata: { ...metadata, revisionId: 'r2' } });
  assert.deepEqual(new Uint8Array(await fs.readFile(first.entry.path)), changed);
  assert.deepEqual(new Uint8Array(await fs.readFile(second.entry.path)), bytes);
  await s.call('projects-update-entry', first.entry.fileEntryId, 'remove');
  assert.equal((await s.call('projects-catalog')).length, 1);
  assert.ok(await fs.stat(first.entry.path));
});

test('startup open waits for renderer readiness and only becomes opened after restore acknowledgement', async t => {
  const s = await setup(t);
  const target = path.join(s.root, 'startup.lum');
  await fs.writeFile(target, bytes);
  s.host.enqueueArgv(['app', '--open-project', target, '--project-request-id', 'launcher-1']);
  assert.equal(s.host.broker.get('launcher-1').state, 'awaiting-user');
  assert.equal(s.sent.length, 0);
  await s.call('projects-ready');
  const response = await s.host.broker.entries.get('launcher-1').promise;
  assert.equal(response.state, 'opening');
  assert.equal(s.sent[0][0], 'project-open');
  await s.call('projects-complete', 'launcher-1', 'opened', { name: 'Startup', projectId: 'project' });
  assert.equal(s.host.broker.get('launcher-1').state, 'opened');
  assert.equal(s.host.broker.get('launcher-1').result.bytes, undefined);
});

test('project IPC denies module frames and arbitrary file entry IDs', async t => {
  const s = await setup(t);
  assert.throws(() => s.handlers.get('projects-catalog')({ sender: s.event.sender, senderFrame: {} }), /denied/);
  await assert.rejects(s.call('projects-open-entry', '../outside'), /Unknown/);
});

test('managed Launcher receives correlated progress and restored receipts in the shared root', async t => {
  const s = await setup(t, true);
  const target = path.join(s.root, 'managed.lum');
  await fs.writeFile(target, bytes);
  s.host.enqueueArgv(['app', '--open-project', target, '--project-request-id', 'launcher-managed']);
  await s.host.flushReceipts();
  const receipt = () => fs.readFile(path.join(s.root, 'shared/projects/open-requests/launcher-managed.json'), 'utf8').then(JSON.parse);
  assert.deepEqual(await receipt(), { protocol: 1, requestId: 'launcher-managed', state: 'awaiting-user', runtimeKey: 'test-runtime' });
  await s.call('projects-ready');
  await s.host.broker.entries.get('launcher-managed').promise;
  await s.call('projects-progress', 'launcher-managed', 'awaiting-user');
  await s.host.flushReceipts();
  assert.equal((await receipt()).state, 'awaiting-user');
  await s.call('projects-complete', 'launcher-managed', 'limited', { name: 'Partially supported', projectId: 'p' });
  await s.host.flushReceipts();
  assert.equal((await receipt()).state, 'limited');
  assert.equal(JSON.parse(await fs.readFile(path.join(s.root, 'shared/projects/catalog.json'), 'utf8'))[0].name, 'Partially supported');
});

test('window close waits for the matching renderer save/discard/cancel decision', async t => {
  const s = await setup(t);
  assert.equal(await s.host.confirmProjectClose(), null);
  await s.call('projects-dirty', true);
  const pending = s.host.confirmProjectClose();
  const [event, id] = s.sent.at(-1);
  assert.equal(event, 'project-close-request');
  assert.equal(await s.call('projects-close-answer', 'wrong-request', true), false);
  assert.equal(s.host.confirmProjectClose(), pending);
  await s.call('projects-close-answer', id, false);
  assert.equal(await pending, false);
  const retry = s.host.confirmProjectClose();
  await s.call('projects-close-answer', s.sent.at(-1)[1], true);
  assert.equal(await retry, true);
});

test('an interrupted atomic replacement keeps the previous project and removes only its own temporary file', async t => {
  const s = await setup(t);
  const target = path.join(s.root, 'art.lum');
  await fs.writeFile(target, 'old');
  await assert.rejects(atomicWrite(target, bytes, { ...fs, rename: async () => { throw new Error('disk error'); } }), /disk error/);
  assert.equal(await fs.readFile(target, 'utf8'), 'old');
  assert.deepEqual(await fs.readdir(s.root), ['art.lum']);
  let removed = false;
  await assert.rejects(atomicWrite(target, bytes, { ...fs, open: async () => { throw new Error('collision'); }, rm: async () => { removed = true; } }), /collision/);
  assert.equal(removed, false);
});

test('a failed recent catalog write does not hide a successful project save', async t => {
  const s = await setup(t);
  await s.call('projects-catalog');
  await fs.mkdir(path.join(s.root, 'projects/catalog.json'), { recursive: true });
  s.dialog.showSaveDialog = async () => ({ filePath: path.join(s.root, 'saved.lum') });
  const result = await s.call('projects-save', { bytes, metadata: { name: 'Saved' } });
  assert.equal(result.state, 'saved');
  assert.ok(result.entry.catalogWarning);
  assert.deepEqual(new Uint8Array(await fs.readFile(result.entry.path)), bytes);
  s.dialog.showSaveDialog = () => assert.fail('the saved path must remain writable');
  await s.call('projects-save', { bytes, fileEntryId: result.entry.fileEntryId });
});

test('a crashed renderer releases close confirmation to the native fallback', async t => {
  const s = await setup(t);
  await s.call('projects-ready');
  await s.call('projects-dirty', true);
  const pending = s.host.confirmProjectClose();
  s.event.sender.emit('render-process-gone', {}, { reason: 'crashed' });
  const result = await Promise.race([pending, new Promise(resolve => setTimeout(() => resolve('hung'), 50))]);
  assert.equal(result, null);
  assert.equal(await s.host.confirmProjectClose(), null);
});

test('an interrupted open is delivered to the replacement renderer exactly once', async t => {
  const s = await setup(t);
  const target = path.join(s.root, 'reload.lum');
  await fs.writeFile(target, bytes);
  await s.call('projects-ready');
  s.host.enqueueArgv(['app', '--open-project', target, '--project-request-id', 'reload-open']);
  await s.host.broker.entries.get('reload-open').promise;
  assert.equal(s.sent.filter(item => item[0] === 'project-open').length, 1);
  s.event.sender.emit('did-navigate', {}, 'file:///app/index.html');
  await s.call('projects-ready');
  await s.call('projects-ready');
  assert.equal(s.sent.filter(item => item[0] === 'project-open').length, 2);
  await s.call('projects-complete', 'reload-open', 'opened', { name: 'Restored' });
  s.event.sender.emit('did-navigate', {}, 'file:///app/index.html');
  await s.call('projects-ready');
  assert.equal(s.sent.filter(item => item[0] === 'project-open').length, 2);
});

test('opens queued during a transient renderer stall resume when it responds', async t => {
  const s = await setup(t);
  const target = path.join(s.root, 'resumed.lum');
  await fs.writeFile(target, bytes);
  await s.call('projects-ready');
  s.event.sender.emit('unresponsive');
  s.host.enqueueArgv(['app', '--open-project', target, '--project-request-id', 'resume-open']);
  assert.equal(s.host.broker.get('resume-open').state, 'awaiting-user');
  s.event.sender.emit('responsive');
  await s.host.broker.entries.get('resume-open').promise;
  assert.equal(s.sent.at(-1)[0], 'project-open');
});

test('in-place saves reject external changes and Save As preserves both versions', async t => {
  const s = await setup(t);
  const target = path.join(s.root, 'original.lum');
  const copy = path.join(s.root, 'copy.lum');
  s.dialog.showSaveDialog = async () => ({ filePath: target });
  const first = await s.call('projects-save', { bytes });
  const external = new Uint8Array([...bytes, 8]);
  const edited = new Uint8Array([...bytes, 9]);
  await fs.writeFile(target, external);
  s.dialog.showSaveDialog = () => assert.fail('conflict must not silently open a dialog');
  await assert.rejects(s.call('projects-save', { bytes: edited, fileEntryId: first.entry.fileEntryId }), /changed outside Lumina/);
  assert.deepEqual(new Uint8Array(await fs.readFile(target)), external);
  s.dialog.showSaveDialog = async () => ({ filePath: copy });
  const saved = await s.call('projects-save', { bytes: edited });
  assert.notEqual(saved.entry.fileEntryId, first.entry.fileEntryId);
  assert.deepEqual(new Uint8Array(await fs.readFile(copy)), edited);
  assert.deepEqual(new Uint8Array(await fs.readFile(target)), external);
});

test('opening establishes the save baseline from the opened bytes', async t => {
  const s = await setup(t);
  const target = path.join(s.root, 'opened.lum');
  await fs.writeFile(target, bytes);
  await s.call('projects-ready');
  s.dialog.showOpenDialog = async () => ({ filePaths: [target] });
  const opened = await s.call('projects-open', 'test-baseline');
  assert.equal(opened.state, 'opening');
  const entry = await s.call('projects-complete', 'test-baseline', 'opened', {});
  const changed = new Uint8Array([...bytes, 4]);
  s.dialog.showSaveDialog = () => assert.fail('in-place save must not open a dialog');
  await s.call('projects-save', { bytes: changed, fileEntryId: entry.fileEntryId });
  assert.deepEqual(new Uint8Array(await fs.readFile(target)), changed);
  await fs.unlink(target);
  await assert.rejects(s.call('projects-save', { bytes, fileEntryId: entry.fileEntryId }), /missing or unreadable/);
});

test('catalog read returns a complete A or B version when catalog.json is replaced during open', async t => {
  const s = await setup(t);
  const catalogFile = path.join(s.root, 'projects', 'catalog.json');
  await fs.mkdir(path.dirname(catalogFile), { recursive: true });
  const versionA = [{ fileEntryId: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', path: path.join(s.root, 'a.lum'), name: 'A' }];
  const versionB = [{ fileEntryId: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', path: path.join(s.root, 'b.lum'), name: 'B' }];
  await fs.writeFile(catalogFile, JSON.stringify(versionA));
  const originalOpen = fs.open;
  fs.open = async (...args) => {
    const isCatalog = String(args[0]).endsWith('catalog.json');
    if (isCatalog && process.platform === 'win32') {
      const replacement = `${catalogFile}.next`;
      await fs.writeFile(replacement, JSON.stringify(versionB));
      await fs.rename(replacement, catalogFile);
      return originalOpen(...args);
    }
    const handle = await originalOpen(...args);
    if (isCatalog) {
      const replacement = `${catalogFile}.next`;
      await fs.writeFile(replacement, JSON.stringify(versionB));
      await fs.rename(replacement, catalogFile);
    }
    return handle;
  };
  try {
    const rows = await s.call('projects-catalog');
    assert.equal(rows.length, 1);
    assert.ok(rows[0].name === 'A' || rows[0].name === 'B');
  } finally {
    fs.open = originalOpen;
  }
});

test('a corrupt catalog degrades without denying an already opened project or overwriting the damaged file', async t => {
  const s = await setup(t);
  const catalogFile = path.join(s.root, 'projects', 'catalog.json');
  await fs.mkdir(path.dirname(catalogFile), { recursive: true });
  await fs.writeFile(catalogFile, '{not-json');
  const target = path.join(s.root, 'opened.lum');
  await fs.writeFile(target, bytes);
  await s.call('projects-ready');
  s.dialog.showOpenDialog = async () => ({ filePaths: [target] });
  const opened = await s.call('projects-open', 'corrupt-catalog-open');
  assert.equal(opened.state, 'opening');
  const entry = await s.call('projects-complete', 'corrupt-catalog-open', 'opened', { name: 'Opened' });
  assert.equal(entry.path, await fs.realpath(target));
  assert.ok(entry.catalogWarning);
  assert.equal(await fs.readFile(catalogFile, 'utf8'), '{not-json');
  s.dialog.showSaveDialog = () => assert.fail('in-place save must keep the opened path');
  await s.call('projects-save', { bytes: new Uint8Array([...bytes, 7]), fileEntryId: entry.fileEntryId });
  assert.deepEqual(new Uint8Array(await fs.readFile(target)), new Uint8Array([...bytes, 7]));
});

test('Save As, bundle export and open share the last chosen project directory', async t => {
  const s = await setup(t);
  const dir = path.join(s.root, 'art');
  await fs.mkdir(dir);
  s.dialog.showSaveDialog = async () => ({ filePath: path.join(dir, 'a.lum') });
  await s.call('projects-save', { bytes, metadata: { name: 'A' } });
  s.dialog.showSaveDialog = async (_, options) => {
    assert.equal(options.defaultPath, path.join(dir, 'art.lumina.zip'));
    return { filePath: path.join(s.root, 'art.lumina.zip') };
  };
  await s.call('projects-save', { bytes, bundle: true, suggestedName: 'art.lumina.zip' });
  s.dialog.showOpenDialog = async (_, options) => {
    assert.equal(options.defaultPath, s.root);
    return { canceled: true };
  };
  assert.equal((await s.call('projects-open')).state, 'cancelled');
});
