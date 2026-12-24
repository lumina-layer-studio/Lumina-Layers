const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createDialogDirectoryStore, pickOpenFiles } = require('../dialog-directory-store.cjs');

function setup(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-picker-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return { root, store: createDialogDirectoryStore(root) };
}

test('six directories survive restart independently, ignore unknown keys and recover deleted parents', t => {
  const { root, store } = setup(t);
  const categories = ['import_image', 'import_model', 'project', 'export_output', 'calibration_material', 'workshop'];
  assert.equal(store.resolveInitialDirectory('export_output', root), root);
  fs.writeFileSync(path.join(root, 'dialog-directories.json'), '{');
  for (const key of categories) {
    const dir = path.join(root, key, 'sub', 'nested');
    fs.mkdirSync(dir, { recursive: true });
    store.rememberPath(key, dir);
  }
  store.rememberPath('__proto__', root);
  const reopened = createDialogDirectoryStore(root);
  for (const key of categories) {
    assert.equal(reopened.resolveInitialDirectory(key, root), path.join(root, key, 'sub', 'nested'));
  }
  assert.equal(reopened.resolveInitialDirectory('__proto__'), undefined);
  fs.rmSync(path.join(root, 'project', 'sub'), { recursive: true });
  assert.equal(reopened.resolveInitialDirectory('project', root), path.join(root, 'project'));
});

test('pick-open-files checks sender and options, returns bytes and remembers only confirmed selections', async t => {
  const { root, store } = setup(t);
  const mainFrame = { url: 'file:///app/index.html' };
  const webContents = { mainFrame };
  const ctx = { store, window: { webContents }, trustedUrl: mainFrame.url,
    event: { sender: webContents, senderFrame: mainFrame },
    options: { category: 'import_image', accept: 'image/jpeg,.png', multiple: true } };
  const file = path.join(root, 'photo.jpg');
  fs.writeFileSync(file, 'photo');
  assert.equal((await pickOpenFiles({ ...ctx, event: {} })).error, 'denied');
  for (const options of [{ category: 'unknown' }, { category: 'project', multiple: 1 }]) {
    assert.equal((await pickOpenFiles({ ...ctx, options })).error, 'invalid');
  }
  let config;
  const result = await pickOpenFiles({ ...ctx, showOpenDialog: async (_, options) => {
    config = options;
    return { filePaths: [file] };
  } });
  assert.deepEqual(config.properties, ['openFile', 'multiSelections']);
  assert.ok(config.filters[0].extensions.includes('jpg'));
  assert.deepEqual(config.filters.at(-1).extensions, ['*']);
  assert.equal(result.files[0].type, 'image/jpeg');
  assert.equal(result.files[0].name, 'photo.jpg');
  assert.equal(new TextDecoder().decode(result.files[0].bytes), 'photo');
  assert.equal(await pickOpenFiles({ ...ctx, showOpenDialog: async (_, options) => {
    config = options;
    return { canceled: true, filePaths: [path.join(os.tmpdir(), 'other.png')] };
  } }), null);
  assert.equal(config.defaultPath, root);
  assert.equal(store.resolveInitialDirectory('import_image'), root);
  assert.equal((await pickOpenFiles({ ...ctx, showOpenDialog: async () => ({ filePaths: [root] }) })).error, 'read-failed');
});
