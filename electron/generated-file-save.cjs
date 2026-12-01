const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { isTrustedMainFrameSender, resolveDefaultSavePath } = require('./generated-file-directory.cjs');
const MAX_GENERATED_FILE_BYTES = 128 * 1024 * 1024;
const pngFormat = { suffix: '.png', name: 'PNG', extension: 'png' };
const formats = {
  project: { suffix: '.lumina.json', name: 'Lumina JSON', extension: 'json' },
  'share-card': pngFormat,
  screenshot: pngFormat,
  svg: { suffix: '.svg', name: 'SVG', extension: 'svg' },
};

function hasSvgEnvelope(bytes) {
  // The vectorizer writes UTF-8 with an optional XML declaration. Inspect the
  // envelope without decoding the paths in a multi-megabyte document.
  const decoder = new TextDecoder();
  const prefix = decoder.decode(bytes.subarray(0, 1024)).replace(/^\s*(?:<\?xml\s+[^?]*\?>\s*)?/, '');
  if (!/^<svg(?=[\s/>])/.test(prefix)) return false;
  if (bytes.byteLength <= 1024 && /^<svg\b[^>]*\/>\s*$/.test(prefix)) return true;
  return /<\/svg>\s*$/.test(decoder.decode(bytes.subarray(-1024)));
}

async function saveGeneratedFile({ event, window, trustedUrl, payload, showSaveDialog, defaultDirectory = '', fileSystem = fs }) {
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
    const choice = await showSaveDialog(window, { defaultPath: resolveDefaultSavePath(defaultDirectory, filename),
      filters: [{ name: format.name, extensions: [format.extension] }] });
    if (choice.canceled || !choice.filePath) return { status: 'canceled' };
    if (!choice.filePath.toLowerCase().endsWith(`.${format.extension}`)) return { status: 'error', code: 'invalid' };
    const candidatePath = path.join(path.dirname(choice.filePath), `.lumina-save-${randomUUID()}.tmp`);
    const handle = await fileSystem.open(candidatePath, 'wx', 0o600);
    temporaryPath = candidatePath;
    try {
      await handle.writeFile(bytes);
      await handle.sync();
    } finally { await handle.close(); }
    await fileSystem.rename(temporaryPath, choice.filePath);
    temporaryPath = undefined;
    return { status: 'saved' };
  } catch (_) {
    return { status: 'error', code: 'write-failed' };
  } finally {
    if (temporaryPath) await fileSystem.unlink(temporaryPath).catch(() => {});
  }
}
module.exports = { MAX_GENERATED_FILE_BYTES, saveGeneratedFile };
