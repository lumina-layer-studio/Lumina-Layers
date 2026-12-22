const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { chooseDownloadPath, saveGeneratedFile, MAX_GENERATED_FILE_BYTES } = require('../generated-file-save.cjs');

function setup(overrides = {}) {
  const mainFrame = { url: 'file:///app/index.html' };
  const webContents = { mainFrame };
  return { event: { sender: webContents, senderFrame: mainFrame }, window: { webContents }, trustedUrl: mainFrame.url,
    payload: { purpose: 'project', filename: 'art.lumina.json', bytes: new TextEncoder().encode('{}') },
    showSaveDialog: async () => ({ canceled: true }), ...overrides };
}
test('cancel does not write', async () => {
  assert.deepEqual(await saveGeneratedFile(setup()), { status: 'canceled' });
});
test('requires actual JSON or a PNG signature for the selected purpose', async () => {
  for (const payload of [
    { purpose: 'project', filename: 'x.lumina.json', bytes: new TextEncoder().encode('not json') },
    { purpose: 'screenshot', filename: 'x.png', bytes: new TextEncoder().encode('not png') },
  ]) assert.equal((await saveGeneratedFile(setup({ payload }))).status, 'error');
  for (const purpose of ['screenshot', 'share-card']) {
    const payload = { purpose, filename: 'x.png', bytes: new Uint8Array([137,80,78,71,13,10,26,10]) };
    assert.equal((await saveGeneratedFile(setup({ payload }))).status, 'canceled');
  }
});
test('only the trusted main window main frame can save', async () => {
  for (const mutate of [s => s.event.sender = {}, s => s.event.senderFrame = { url: s.trustedUrl }, s => s.trustedUrl = 'https://evil.test']) {
    const s = setup({ showSaveDialog: () => assert.fail('must not open') }); mutate(s);
    assert.equal((await saveGeneratedFile(s)).status, 'error');
  }
});
test('invalid names, types, and oversized payloads are rejected before dialog', async () => {
  for (const update of [{ filename: '../evil.lumina.json' }, { filename: 'x.exe' }, { filename: 'CON.lumina.json' }, { purpose: 'other' }, { purpose: { toString: null } }, { purpose: ['screenshot'], filename: 'x.png', bytes: new Uint8Array([137,80,78,71,13,10,26,10]) }, { bytes: new Uint8Array(MAX_GENERATED_FILE_BYTES + 1) }]) {
    assert.equal((await saveGeneratedFile(setup({ payload: { ...setup().payload, ...update }, showSaveDialog: () => assert.fail('must not open') }))).status, 'error');
  }
});
test('project dialog uses the native JSON extension', async () => {
  let actualExtensions;
  await saveGeneratedFile(setup({ showSaveDialog: async (_owner, options) => {
    actualExtensions = options.filters[0].extensions;
    return { canceled: true };
  } }));
  assert.deepEqual(actualExtensions, ['json']);
});
test('saves the entire generated SVG after a delayed native dialog', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-save-svg-'));
  t.after(() => fs.rm(dir, { recursive: true, force: true }));
  const target = path.join(dir, 'output.svg');
  const bytes = Buffer.alloc(13_390_286, ' ');
  bytes.write('<?xml version="1.0" encoding="UTF-8"?>\r\n<svg data-lumina-origin="image-vectorizer" xmlns="http://www.w3.org/2000/svg">');
  const lastShape = Buffer.from('<path d="M1 1L2 3Z"/>\r\n</svg>\r\n');
  lastShape.copy(bytes, bytes.length - lastShape.length);
  const payload = { purpose: 'svg', filename: 'vectorized.svg', bytes };
  let finishDialog;
  const save = saveGeneratedFile(setup({ payload, defaultDirectory: dir, showSaveDialog: (_window, options) => {
    assert.equal(options.defaultPath, path.join(dir, 'vectorized.svg'));
    assert.deepEqual(options.filters[0].extensions, ['svg']);
    return new Promise(resolve => { finishDialog = resolve; });
  } }));
  assert.equal(typeof finishDialog, 'function', 'the generated SVG must reach the native dialog');
  assert.deepEqual(await fs.readdir(dir), []);
  finishDialog({ canceled: false, filePath: target });
  assert.deepEqual(await save, { status: 'saved' });
  assert.ok((await fs.readFile(target)).equals(bytes), 'every byte, including the final shape and CRLF, must survive');
  assert.deepEqual(await fs.readdir(dir), ['output.svg']);
});
test('SVG saving rejects mislabeled content and respects cancellation or a changed extension', async () => {
  const payload = { purpose: 'svg', filename: 'vectorized.svg', bytes: Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"/>') };
  assert.deepEqual(await saveGeneratedFile(setup({ payload })), { status: 'canceled' });
  for (const content of ['<html><svg></svg></html>', '<svg-script/>', '<?xml version="1.0"?><html/>', '<svg><path/>']) {
    assert.deepEqual(await saveGeneratedFile(setup({ payload: { ...payload, bytes: Buffer.from(content) },
      showSaveDialog: () => assert.fail('invalid content must not reach the dialog') })), { status: 'error', code: 'invalid' });
  }
  assert.deepEqual(await saveGeneratedFile(setup({ payload, showSaveDialog: async () => ({ filePath: 'output.html' }) })),
    { status: 'error', code: 'invalid' });
});
test('failed exclusive create never deletes a file it does not own', async () => {
  let deletes = 0;
  const result = await saveGeneratedFile(setup({
    showSaveDialog: async () => ({ canceled: false, filePath: '/tmp/art.lumina.json' }),
    fileSystem: { open: async () => { throw new Error('EEXIST'); }, unlink: async () => { deletes++; } },
  }));
  assert.equal(result.status, 'error');
  assert.equal(deletes, 0);
});
test('writes exact bytes via bound handle and keeps old target when overwrite fails before commit', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-save-test-'));
  const target = path.join(dir, 'renamed.json');
  try {
    await fs.writeFile(target, 'old');
    const s = setup({ showSaveDialog: async () => ({ filePath: target, canceled: false }) });
    assert.equal((await saveGeneratedFile({ ...s, fileSystem: { ...fs, open: async () => { throw new Error('write failed'); } } })).status, 'error');
    assert.equal(await fs.readFile(target, 'utf8'), 'old');
    assert.deepEqual(await fs.readdir(dir), ['renamed.json']);
    assert.equal((await saveGeneratedFile(s)).status, 'saved');
    assert.equal(await fs.readFile(target, 'utf8'), '{}');
  } finally { await fs.rm(dir, { recursive: true, force: true }); }
});

test('Windows download filters follow the suggested artifact and preserve explicit extensions', () => {
  for (const [source, name, expected, filter] of [
    ['model.3mf', 'part', 'part.3mf', '3mf'],
    ['model.3mf', 'part.3mf', 'part.3mf', '3mf'],
    ['model.3mf', 'part.3MF', 'part.3MF', '3mf'],
    ['model.3mf', 'part. ', 'part.3mf', '3mf'],
    ['tiles.ZIP', 'part', 'part.zip', 'zip'],
    ['tiles.zip', 'part.zip', 'part.zip', 'zip'],
    ['model.3mf', 'custom.zip', 'custom.zip', '3mf'],
  ]) {
    const selected = chooseDownloadPath({
      filename: source, pathApi: path.win32,
      showSaveDialogSync(options) {
        assert.deepEqual(options.filters[0].extensions, [filter]);
        assert.deepEqual(options.filters.at(-1).extensions, ['*']);
        return 'D:\\folder.v1\\sub\\..\\' + name;
      },
      existsSync: () => false,
    });
    assert.equal(selected, 'D:\\folder.v1\\' + expected);
  }
});

test('a suffix added after the native dialog requires overwrite consent on the final path', () => {
  const target = 'D:\\part.3mf';
  const options = {
    filename: 'model.3mf', pathApi: path.win32, showSaveDialogSync: () => 'D:\\part',
    existsSync: file => file === target,
  };
  assert.equal(chooseDownloadPath({ ...options, confirmOverwrite: file => {
    assert.equal(file, target);
    return false;
  } }), null);
  assert.equal(chooseDownloadPath({ ...options, confirmOverwrite: () => true }), target);
  assert.equal(chooseDownloadPath({ ...options, showSaveDialogSync: () => undefined }), null);
});

test('other platforms and unknown downloads keep the native selection', () => {
  for (const [filename, pathApi, selected] of [
    ['model.3mf', path.posix, '/tmp/renamed'],
    ['unknown.bin', path.win32, 'D:\\renamed'],
  ]) {
    assert.equal(chooseDownloadPath({
      filename, pathApi, showSaveDialogSync(options) {
        assert.deepEqual(options.filters, [{ name: 'All Files', extensions: ['*'] }]);
        return selected;
      },
    }), selected);
  }
});

test('R6 P0-1: new file save refuses symlink swap to protected directory and preserves sentinel', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r6-new-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const userDir = path.join(root, 'user');
  const backupDir = path.join(root, 'user-old');
  const protectedDir = path.join(root, 'protected');
  await fs.mkdir(userDir);
  await fs.mkdir(protectedDir);
  await fs.writeFile(path.join(protectedDir, 'a.svg'), 'KEEP');

  const payload = { purpose: 'svg', filename: 'a.svg', bytes: Buffer.from('<svg/>') };
  const target = path.join(userDir, 'a.svg');
  let swapped = false;
  const wrappedFs = {
    ...fs,
    link: async (src, dst) => {
      if (!swapped) {
        swapped = true;
        await fs.rename(userDir, backupDir);
        await fs.symlink(protectedDir, userDir, process.platform === 'win32' ? 'junction' : 'dir');
      }
      return fs.link(src, dst);
    },
  };
  const result = await saveGeneratedFile(setup({
    payload,
    showSaveDialog: async () => ({ canceled: false, filePath: target }),
    isForbiddenSaveTarget: (p) => path.resolve(p).startsWith(path.resolve(protectedDir)),
    fileSystem: wrappedFs,
  }));
  assert.equal(result.status, 'error');
  assert.equal(await fs.readFile(path.join(protectedDir, 'a.svg'), 'utf8'), 'KEEP');
});

test('R6 P0-1: explicit overwrite stages temp file and never overwrites protected dir on symlink swap', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r6-overwrite-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const userDir = path.join(root, 'user');
  const backupDir = path.join(root, 'user-old');
  const protectedDir = path.join(root, 'protected');
  await fs.mkdir(userDir);
  await fs.mkdir(protectedDir);
  const target = path.join(userDir, 'a.svg');
  await fs.writeFile(target, '<svg>OLD</svg>');
  await fs.writeFile(path.join(protectedDir, 'a.svg'), 'KEEP');

  const payload = { purpose: 'svg', filename: 'a.svg', bytes: Buffer.from('<svg/>') };
  let swapped = false;
  const wrappedFs = {
    ...fs,
    open: async (filePath, flags, mode) => {
      const fh = await fs.open(filePath, flags, mode);
      if (!swapped && path.basename(filePath).startsWith('.lumina-save-')) {
        const origClose = fh.close.bind(fh);
        fh.close = async () => {
          await origClose();
          if (!swapped) {
            swapped = true;
            await fs.rename(userDir, backupDir);
            await fs.symlink(protectedDir, userDir, process.platform === 'win32' ? 'junction' : 'dir');
          }
        };
      }
      return fh;
    },
  };
  const result = await saveGeneratedFile(setup({
    payload,
    showSaveDialog: async () => ({ canceled: false, filePath: target }),
    isForbiddenSaveTarget: (p) => path.resolve(p).startsWith(path.resolve(protectedDir)),
    fileSystem: wrappedFs,
  }));
  assert.equal(result.status, 'error');
  assert.equal(result.code, 'forbidden-target');
  assert.equal(await fs.readFile(path.join(protectedDir, 'a.svg'), 'utf8'), 'KEEP');
});

test('R7 P0-1a: overwrite write failure (ENOSPC) preserves existing OLD target byte-for-byte', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r7-enospc-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const target = path.join(root, 'a.svg');
  const oldContent = '<svg xmlns="http://www.w3.org/2000/svg"><text>OLD</text></svg>';
  await fs.writeFile(target, oldContent, 'utf8');

  const wrappedFs = {
    ...fs,
    open: async (filePath, flags, mode) => {
      const fh = await fs.open(filePath, flags, mode);
      const origWriteFile = fh.writeFile.bind(fh);
      fh.writeFile = async () => {
        const err = new Error('no space left on device');
        err.code = 'ENOSPC';
        throw err;
      };
      fh._origWriteFile = origWriteFile;
      return fh;
    },
  };
  const result = await saveGeneratedFile(setup({
    payload: { purpose: 'svg', filename: 'a.svg', bytes: Buffer.from('<svg>NEW</svg>') },
    showSaveDialog: async () => ({ canceled: false, filePath: target }),
    fileSystem: wrappedFs,
  }));
  assert.deepEqual(result, { status: 'error', code: 'write-failed' });
  assert.equal(await fs.readFile(target, 'utf8'), oldContent);
});

test('R7 P0-1b: overwriting a hard link to an archived library SVG never mutates the library original inode', async t => {
  const { createHash } = require('node:crypto');
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r7-hardlink-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const libraryDir = path.join(root, 'library', 'objects');
  const userDir = path.join(root, 'user');
  await fs.mkdir(libraryDir, { recursive: true });
  await fs.mkdir(userDir, { recursive: true });

  const archivedSvg = path.join(libraryDir, 'archived.svg');
  const origBytes = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>');
  const origSha = createHash('sha256').update(origBytes).digest('hex');
  await fs.writeFile(archivedSvg, origBytes);

  const externalHardLink = path.join(userDir, 'a.svg');
  await fs.link(archivedSvg, externalHardLink);

  const newBytes = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>');
  const result = await saveGeneratedFile(setup({
    payload: { purpose: 'svg', filename: 'a.svg', bytes: newBytes },
    showSaveDialog: async () => ({ canceled: false, filePath: externalHardLink }),
    isForbiddenSaveTarget: (p) => path.resolve(p).startsWith(path.resolve(libraryDir)),
  }));
  assert.deepEqual(result, { status: 'saved' });
  assert.equal(await fs.readFile(externalHardLink, 'utf8'), newBytes.toString('utf8'));
  const archivedAfter = await fs.readFile(archivedSvg);
  assert.equal(createHash('sha256').update(archivedAfter).digest('hex'), origSha);
  assert.equal(archivedAfter.toString('utf8'), origBytes.toString('utf8'));
});

test('R6 P0-1: failed publish cleanup never deletes a same-named sentinel in a replaced ordinary directory', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r6-cleanup-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const userDir = path.join(root, 'user');
  const backupDir = path.join(root, 'user-old');
  await fs.mkdir(userDir);
  const target = path.join(userDir, 'a.svg');
  const payload = { purpose: 'svg', filename: 'a.svg', bytes: Buffer.from('<svg/>') };
  let sentinelPath = null;
  const wrappedFs = {
    ...fs,
    link: async (src) => {
      const tmpName = path.basename(src);
      await fs.rename(userDir, backupDir);
      await fs.mkdir(userDir);
      sentinelPath = path.join(userDir, tmpName);
      await fs.writeFile(sentinelPath, 'SENTINEL');
      throw new Error('injected publish failure');
    },
  };
  const result = await saveGeneratedFile(setup({
    payload,
    showSaveDialog: async () => ({ canceled: false, filePath: target }),
    fileSystem: wrappedFs,
  }));
  assert.equal(result.status, 'error');
  assert.ok(sentinelPath);
  assert.equal(await fs.readFile(sentinelPath, 'utf8'), 'SENTINEL');
});

test('R9 P0-1: non-sticky world-writable 0777 directory is rejected for create, write-fail, and overwrite without touching sentinels or creating temps', { skip: process.platform === 'win32' }, async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r9-worldwritable-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const sharedDir = path.join(root, 'shared-0777');
  await fs.mkdir(sharedDir);
  await fs.chmod(sharedDir, 0o777);
  const st = await fs.stat(sharedDir);
  assert.equal(st.mode & 0o7777, 0o777);

  const sentinel = path.join(sharedDir, 'existing.svg');
  await fs.writeFile(sentinel, 'SENTINEL', 'utf8');

  // 1) New file save rejected before creating any temp file
  const newTarget = path.join(sharedDir, 'new.svg');
  const createRes = await saveGeneratedFile(setup({
    payload: { purpose: 'svg', filename: 'new.svg', bytes: Buffer.from('<svg>NEW</svg>') },
    showSaveDialog: async () => ({ canceled: false, filePath: newTarget }),
  }));
  assert.deepEqual(createRes, { status: 'error', code: 'unsafe-directory' });
  assert.equal(await fs.readFile(sentinel, 'utf8'), 'SENTINEL');
  assert.deepEqual(await fs.readdir(sharedDir), ['existing.svg']);

  // 2) Write-failure (ENOSPC) path rejected before open/temp creation
  let openCalled = false;
  const enospcFs = {
    ...fs,
    open: async (...args) => {
      openCalled = true;
      return fs.open(...args);
    },
  };
  const failRes = await saveGeneratedFile(setup({
    payload: { purpose: 'svg', filename: 'fail.svg', bytes: Buffer.from('<svg>FAIL</svg>') },
    showSaveDialog: async () => ({ canceled: false, filePath: path.join(sharedDir, 'fail.svg') }),
    fileSystem: enospcFs,
  }));
  assert.deepEqual(failRes, { status: 'error', code: 'unsafe-directory' });
  assert.equal(openCalled, false);
  assert.equal(await fs.readFile(sentinel, 'utf8'), 'SENTINEL');
  assert.deepEqual(await fs.readdir(sharedDir), ['existing.svg']);

  // 3) Overwrite existing sentinel rejected without modifying or deleting sentinel
  const overwriteRes = await saveGeneratedFile(setup({
    payload: { purpose: 'svg', filename: 'existing.svg', bytes: Buffer.from('<svg>OVERWRITE</svg>') },
    showSaveDialog: async () => ({ canceled: false, filePath: sentinel }),
  }));
  assert.deepEqual(overwriteRes, { status: 'error', code: 'unsafe-directory' });
  assert.equal(await fs.readFile(sentinel, 'utf8'), 'SENTINEL');
  assert.deepEqual(await fs.readdir(sharedDir), ['existing.svg']);
});

test('R9 P0-1: sticky-bit 01777 and trusted 0755/0700 directories allow create, overwrite, hard-link safety, and ENOSPC preservation', { skip: process.platform === 'win32' }, async t => {
  const { createHash } = require('node:crypto');
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-r9-sticky-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));

  for (const mode of [0o1777, 0o755, 0o700]) {
    const dir = path.join(root, `dir-${mode.toString(8)}`);
    const archiveDir = path.join(root, `archive-${mode.toString(8)}`);
    await fs.mkdir(dir);
    await fs.mkdir(archiveDir);
    await fs.chmod(dir, mode);
    const st = await fs.stat(dir);
    assert.equal(st.mode & 0o7777, mode);

    // Create new file
    const target = path.join(dir, 'work.svg');
    const v1 = Buffer.from('<svg>V1</svg>');
    assert.deepEqual(await saveGeneratedFile(setup({
      payload: { purpose: 'svg', filename: 'work.svg', bytes: v1 },
      showSaveDialog: async () => ({ canceled: false, filePath: target }),
    })), { status: 'saved' });
    assert.equal(await fs.readFile(target, 'utf8'), '<svg>V1</svg>');

    // Overwrite existing file
    const v2 = Buffer.from('<svg>V2</svg>');
    assert.deepEqual(await saveGeneratedFile(setup({
      payload: { purpose: 'svg', filename: 'work.svg', bytes: v2 },
      showSaveDialog: async () => ({ canceled: false, filePath: target }),
    })), { status: 'saved' });
    assert.equal(await fs.readFile(target, 'utf8'), '<svg>V2</svg>');

    // Hard-link overwrite preserves archived original
    const archived = path.join(archiveDir, 'orig.svg');
    const origBytes = Buffer.from('<svg>ARCHIVED</svg>');
    const origSha = createHash('sha256').update(origBytes).digest('hex');
    await fs.writeFile(archived, origBytes);
    const linked = path.join(dir, 'linked.svg');
    await fs.link(archived, linked);
    assert.deepEqual(await saveGeneratedFile(setup({
      payload: { purpose: 'svg', filename: 'linked.svg', bytes: Buffer.from('<svg>REPLACED</svg>') },
      showSaveDialog: async () => ({ canceled: false, filePath: linked }),
    })), { status: 'saved' });
    assert.equal(await fs.readFile(linked, 'utf8'), '<svg>REPLACED</svg>');
    assert.equal(createHash('sha256').update(await fs.readFile(archived)).digest('hex'), origSha);

    // ENOSPC preserves OLD bytes
    const enospcFs = {
      ...fs,
      open: async (filePath, flags, openMode) => {
        const fh = await fs.open(filePath, flags, openMode);
        fh.writeFile = async () => {
          const err = new Error('no space left on device');
          err.code = 'ENOSPC';
          throw err;
        };
        return fh;
      },
    };
    assert.deepEqual(await saveGeneratedFile(setup({
      payload: { purpose: 'svg', filename: 'work.svg', bytes: Buffer.from('<svg>FAIL</svg>') },
      showSaveDialog: async () => ({ canceled: false, filePath: target }),
      fileSystem: enospcFs,
    })), { status: 'error', code: 'write-failed' });
    assert.equal(await fs.readFile(target, 'utf8'), '<svg>V2</svg>');
  }
});

test('R18 Windows path normalization rejects forbidden target before any disk I/O regardless of drive case', async () => {
  let openCalled = false;
  const protectedWinRoot = 'C:\\Users\\Demo\\AppData\\Roaming\\Lumina\\library\\v1';
  const candidateWinPath = 'c:\\users\\demo\\appdata\\roaming\\lumina\\library\\v1\\objects\\a.svg';
  const normalizeWin = (p) => path.win32.resolve(p).toLowerCase();
  const isForbiddenWin = (p) => {
    const norm = normalizeWin(p);
    const root = normalizeWin(protectedWinRoot);
    return norm === root || norm.startsWith(`${root}\\`);
  };
  const result = await saveGeneratedFile(setup({
    payload: { purpose: 'svg', filename: 'a.svg', bytes: Buffer.from('<svg/>') },
    showSaveDialog: async () => ({ canceled: false, filePath: candidateWinPath }),
    isForbiddenSaveTarget: isForbiddenWin,
    fileSystem: {
      ...fs,
      open: async () => {
        openCalled = true;
        throw new Error('open must not be called for forbidden targets');
      },
    },
  }));
  assert.deepEqual(result, { status: 'error', code: 'forbidden-target' });
  assert.equal(openCalled, false);
});

test('downloads distinguish calibration kits, LUTs and material archives from print outputs', () => {
  const { downloadCategory } = require('../generated-file-save.cjs');
  for (const name of ['Lumina_Calibration_Kit_8C.zip', 'single_stage_white.3mf', 'Lumina_SingleStage_Kit_1.zip',
    'lumina_materials_3_123.zip', 'Calibration-123.json', 'test.npz', 'source.lut.zip', 'merged.json', 'temp_8c_full_page_2.json', 'lumina_lut.json']) {
    assert.equal(downloadCategory(name), 'calibration_material', name);
  }
  for (const name of ['Lumina_Batch_123.zip', 'diagnostics.zip', 'material_Lumina_HiFi_4C_1.3mf', 'MaterialRecipeSwatch_2x.3mf', 'art_Lumina_ColorCard_4C_1.3mf']) {
    assert.equal(downloadCategory(name), 'export_output', name);
  }
});

test('generated saves remember the successful destination by purpose only', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'lumina-purpose-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const dialogDirectories = require('../dialog-directory-store.cjs').createDialogDirectoryStore(root);
  for (const purpose of ['share-card', 'screenshot']) {
    const category = purpose === 'share-card' ? 'project' : 'export_output';
    const dir = path.join(root, category);
    await fs.mkdir(dir);
    const payload = { purpose, filename: 'art.png', bytes: new Uint8Array([137,80,78,71,13,10,26,10]) };
    const result = await saveGeneratedFile(setup({ payload, dialogDirectories, defaultDirectory: root,
      showSaveDialog: async (_, options) => {
        assert.equal(options.defaultPath, path.join(root, 'art.png'));
        return { filePath: path.join(dir, 'art.png') };
      } }));
    assert.equal(result.status, 'saved');
    assert.equal(dialogDirectories.resolveInitialDirectory(category), dir);
  }
  await saveGeneratedFile(setup({ dialogDirectories }));
  assert.equal(dialogDirectories.resolveInitialDirectory('project'), path.join(root, 'project'));
});
