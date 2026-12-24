const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { normalizeGeneratedFileDirectory, isTrustedMainFrameSender } = require('./generated-file-directory.cjs');

const categories = new Set([
  'import_image', 'import_model', 'project', 'export_output', 'calibration_material', 'workshop',
]);

function isDirectory(value) {
  return fs.statSync(value, { throwIfNoEntry: false })?.isDirectory();
}

function createDialogDirectoryStore(userData) {
  const file = path.join(userData, 'dialog-directories.json');
  function read() {
    try {
      const data = JSON.parse(fs.readFileSync(file, 'utf8'));
      return Object.fromEntries(Object.entries(data).filter(([key, dir]) =>
        categories.has(key) && normalizeGeneratedFileDirectory(dir)));
    } catch (error) {
      // Never replace other categories after a transient filesystem read error.
      return error.code && error.code !== 'ENOENT' ? null : {};
    }
  }

  function resolveInitialDirectory(category, fallbackDir) {
    if (!categories.has(category)) return undefined;
    let dir = read()?.[category];
    while (dir) {
      try { if (isDirectory(dir)) return dir; } catch { /* Try the parent. */ }
      const parent = path.dirname(dir);
      if (parent === dir) break;
      dir = parent;
    }
    const fallback = normalizeGeneratedFileDirectory(fallbackDir);
    try { if (fallback && isDirectory(fallback)) return fallback; } catch { /* OS default */ }
    return undefined;
  }

  function update(category, selected) {
    const temp = file + '.' + randomUUID() + '.tmp';
    try {
      const data = read();
      if (!data) return;
      if (selected) data[category] = isDirectory(selected) ? selected : path.dirname(selected);
      else delete data[category];
      fs.writeFileSync(temp, JSON.stringify(data), { flag: 'wx', mode: 0o600 });
      fs.renameSync(temp, file);
    } catch {
      try { fs.unlinkSync(temp); } catch { /* Optional preference only. */ }
    }
  }

  function rememberPath(category, selected) {
    if (categories.has(category) && normalizeGeneratedFileDirectory(selected)) update(category, selected);
  }

  return { resolveInitialDirectory, rememberPath, clearExportDirectory: () => update('export_output') };
}

const types = {
  jpg: 'image/jpeg', jpeg: 'image/jpeg', jfif: 'image/jpeg', png: 'image/png',
  gif: 'image/gif', webp: 'image/webp', svg: 'image/svg+xml', heic: 'image/heic',
  heif: 'image/heif', bmp: 'image/bmp', tif: 'image/tiff', tiff: 'image/tiff', avif: 'image/avif',
  json: 'application/json', zip: 'application/zip',
  xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
};

function filtersFor(accept) {
  const extensions = new Set();
  for (const token of accept.toLowerCase().split(',').map(value => value.trim())) {
    if (/^\.[a-z0-9]+([.-][a-z0-9]+)*$/.test(token)) extensions.add(token.slice(1));
    for (const [ext, mime] of Object.entries(types)) {
      if (mime === token || (token === 'image/*' && mime.startsWith('image/'))) extensions.add(ext);
    }
  }
  const filters = [{ name: 'All Files', extensions: ['*'] }];
  if (extensions.size) filters.unshift({ name: 'Supported Files', extensions: [...extensions] });
  return filters;
}

async function pickOpenFiles({ event, window, trustedUrl, store, options, showOpenDialog }) {
  if (!isTrustedMainFrameSender(event, window, trustedUrl)) return { error: 'denied' };
  const { category, accept = '', multiple = false, title } = options ?? {};
  if (!categories.has(category) || typeof accept !== 'string' || accept.length > 4096 ||
      typeof multiple !== 'boolean' || (title !== undefined && typeof title !== 'string')) {
    return { error: 'invalid' };
  }
  try {
    const choice = await showOpenDialog(window, {
      title, defaultPath: store.resolveInitialDirectory(category), filters: filtersFor(accept),
      properties: multiple ? ['openFile', 'multiSelections'] : ['openFile'],
    });
    if (choice.canceled || !choice.filePaths.length) return null;
    store.rememberPath(category, choice.filePaths[0]);
    const files = [];
    let total = 0;
    for (const file of choice.filePaths) {
      const handle = await fs.promises.open(file, 'r');
      try {
        const stat = await handle.stat();
        if (!stat.isFile()) return { error: 'read-failed' };
        total += stat.size;
        if (total > 512 * 1024 * 1024) return { error: 'too-large' };
        const bytes = new Uint8Array(stat.size);
        for (let offset = 0; offset < bytes.length;) {
          const { bytesRead } = await handle.read(bytes, offset, bytes.length - offset, offset);
          if (!bytesRead) return { error: 'read-failed' };
          offset += bytesRead;
        }
        const ext = path.extname(file).slice(1).toLowerCase();
        files.push({ name: path.basename(file), type: Object.hasOwn(types, ext) ? types[ext] : '',
          lastModified: stat.mtimeMs, bytes });
      } finally { await handle.close(); }
    }
    return { files };
  } catch { return { error: 'read-failed' }; }
}

module.exports = { createDialogDirectoryStore, pickOpenFiles };
