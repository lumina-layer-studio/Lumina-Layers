const fs = require('node:fs/promises');
const { existsSync: fileExists } = require('node:fs');
const path = require('node:path');
const { createHash, randomBytes } = require('node:crypto');
const { isTrustedMainFrameSender, resolveDefaultSavePath } = require('./generated-file-directory.cjs');
const MAX_GENERATED_FILE_BYTES = 128 * 1024 * 1024;
const pngFormat = { suffix: '.png', name: 'PNG', extension: 'png' };
const formats = {
  project: { suffix: '.lumina.json', name: 'Lumina JSON', extension: 'json' },
  'share-card': pngFormat,
  screenshot: pngFormat,
  svg: { suffix: '.svg', name: 'SVG', extension: 'svg' },
};

const downloadExtensions = new Set([
  '3mf', 'zip', 'glb', 'stl', 'obj', 'csv', 'npy', 'npz',
  ...Object.values(formats).map(format => format.extension),
]);

function downloadCategory(filename, url) {
  let pathname = '';
  try { pathname = new URL(url).pathname; } catch { /* Filename alone is sufficient. */ }
  if (/^\/api\/(lut|extractor|calibration|material-registry|gradient-card)(\/|$)/i.test(pathname) ||
      /\.(npy|npz|msgpack|lut\.zip)$/i.test(filename) ||
      /^(merged|temp_(5c_ext|8c(_full)?)_page|stage_a)(_.+)?\.json$/i.test(filename) ||
      /^(lumina[_-])?(materials?|lut)([_-].*)?\.(zip|json)$/i.test(filename) ||
      /^(lumina[_-])?(calibration|single[_-]?stage|gradient[_-]?card)([_-].*)?\.(zip|3mf|json)$/i.test(filename)) {
    return 'calibration_material';
  }
  return 'export_output';
}

function chooseDownloadPath({
  filename, defaultDirectory, showSaveDialogSync, confirmOverwrite,
  pathApi = path, existsSync = fileExists,
}) {
  const extension = pathApi.extname(filename).slice(1).toLowerCase();
  const repairSuffix = pathApi === path.win32 && downloadExtensions.has(extension);
  const filters = [{ name: 'All Files', extensions: ['*'] }];
  if (repairSuffix) filters.unshift({ name: extension.toUpperCase(), extensions: [extension] });
  const selected = showSaveDialogSync({
    defaultPath: resolveDefaultSavePath(defaultDirectory, filename), filters,
  });
  if (!selected) return null;
  if (!repairSuffix) return selected;
  if (!pathApi.isAbsolute(selected)) return null;
  const normalized = pathApi.normalize(selected);
  const base = pathApi.basename(normalized).replace(/[. ]+$/, '');
  if (!base) return null;
  const finalName = pathApi.extname(base) ? base : base + '.' + extension;
  const target = pathApi.join(pathApi.dirname(normalized), finalName);
  // The native dialog only confirmed the path it returned, before suffix repair.
  if (target !== normalized && existsSync(target) && !confirmOverwrite(target)) return null;
  return target;
}

function hasSvgEnvelope(bytes) {
  // The vectorizer writes UTF-8 with an optional XML declaration. Inspect the
  // envelope without decoding the paths in a multi-megabyte document.
  const decoder = new TextDecoder();
  const prefix = decoder.decode(bytes.subarray(0, 1024)).replace(/^\s*(?:<\?xml\s+[^?]*\?>\s*)?/, '');
  if (!/^<svg(?=[\s/>])/.test(prefix)) return false;
  if (bytes.byteLength <= 1024 && /^<svg\b[^>]*\/>\s*$/.test(prefix)) return true;
  return /<\/svg>\s*$/.test(decoder.decode(bytes.subarray(-1024)));
}

async function saveGeneratedFile({ event, window, trustedUrl, payload, showSaveDialog, dialogDirectories, defaultDirectory = '', fileSystem = fs, isForbiddenSaveTarget = null, onSaved = null }) {
  if (!isTrustedMainFrameSender(event, window, trustedUrl)) {
    return { status: 'error', code: 'denied' };
  }
  const { purpose, filename, bytes } = payload ?? {};
  const format = typeof purpose === 'string' && Object.hasOwn(formats, purpose) ? formats[purpose] : null;
  if (!format || typeof filename !== 'string' || filename.length > 180 ||
      /[\\/<>:"|?*\x00-\x1f]/.test(filename) || filename.startsWith('.') ||
      /^(con|prn|aux|nul|com[1-9]|lpt[1-9])\./i.test(filename) ||
      !filename.endsWith(format.suffix) || !(bytes instanceof Uint8Array) || !bytes.byteLength) {
    return { status: 'error', code: 'invalid' };
  }
  if (bytes.byteLength > MAX_GENERATED_FILE_BYTES) return { status: 'error', code: 'too-large' };
  try {
    if (purpose === 'project') {
      JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
    } else if (purpose === 'svg') {
      if (!hasSvgEnvelope(bytes)) return { status: 'error', code: 'invalid' };
    } else if (![137, 80, 78, 71, 13, 10, 26, 10].every((value, index) => bytes[index] === value)) {
      return { status: 'error', code: 'invalid' };
    }
  } catch (_) { return { status: 'error', code: 'invalid' }; }
  let temporaryPath;
  try {
    const category = purpose === 'project' || purpose === 'share-card' ? 'project' : 'export_output';
    const directory = dialogDirectories?.resolveInitialDirectory(category, defaultDirectory) ?? defaultDirectory;
    const choice = await showSaveDialog(window, { defaultPath: resolveDefaultSavePath(directory, filename),
      filters: [{ name: format.name, extensions: [format.extension] }] });
    if (choice.canceled || !choice.filePath) return { status: 'canceled' };
    if (!choice.filePath.toLowerCase().endsWith(`.${format.extension}`)) return { status: 'error', code: 'invalid' };
    if (typeof isForbiddenSaveTarget === 'function' && isForbiddenSaveTarget(choice.filePath)) {
      return { status: 'error', code: 'forbidden-target' };
    }
    const targetDir = path.dirname(choice.filePath);
    const targetBase = path.basename(choice.filePath);
    const realTargetDir = typeof fileSystem.realpath === 'function' ? await fileSystem.realpath(targetDir) : targetDir;
    const resolvedTarget = path.join(realTargetDir, targetBase);
    if (typeof isForbiddenSaveTarget === 'function' && isForbiddenSaveTarget(resolvedTarget)) {
      return { status: 'error', code: 'forbidden-target' };
    }
    let destExistedBefore = false;
    if (typeof fileSystem.lstat === 'function') {
      try {
        const dstSt = await fileSystem.lstat(resolvedTarget);
        if (dstSt.isSymbolicLink() || !dstSt.isFile()) return { status: 'error', code: 'forbidden-target' };
        destExistedBefore = true;
      } catch (err) {
        if (!err || err.code !== 'ENOENT') throw err;
      }
    }
    const expectedSha256 = createHash('sha256').update(bytes).digest('hex');
    const candidatePath = path.join(realTargetDir, `.lumina-save-${randomBytes(16).toString('hex')}.tmp`);
    const handle = await fileSystem.open(candidatePath, 'wx', 0o600);
    temporaryPath = candidatePath;
    try {
      await handle.writeFile(bytes);
      await handle.sync();
    } finally { await handle.close(); }
    if (!destExistedBefore && typeof fileSystem.link === 'function') {
      await fileSystem.link(temporaryPath, resolvedTarget);
      await fileSystem.unlink(temporaryPath).catch(() => {});
    } else {
      await fileSystem.rename(temporaryPath, resolvedTarget);
    }
    temporaryPath = undefined;
    dialogDirectories?.rememberPath(category, choice.filePath);
    if (typeof onSaved === 'function') {
      try {
        await onSaved({
          filePath: choice.filePath,
          purpose,
          filename,
          format: format.extension,
          bytesLength: bytes.byteLength,
          expectedSha256,
        });
      } catch (_) {
        // Never fail or roll back a completed user save if library indexing fails.
      }
    }
    return { status: 'saved' };
  } catch (_) {
    return { status: 'error', code: 'write-failed' };
  } finally {
    if (temporaryPath) {
      await fileSystem.unlink(temporaryPath).catch(() => {});
    }
  }
}
module.exports = { chooseDownloadPath, downloadCategory, MAX_GENERATED_FILE_BYTES, saveGeneratedFile };
