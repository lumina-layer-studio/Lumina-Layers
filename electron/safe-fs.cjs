const fs = require('node:fs');
const path = require('node:path');
const { randomBytes } = require('node:crypto');

function validateSingleSegmentName(name, fieldName = 'filename') {
  if (typeof name !== 'string' || !name || name === '.' || name === '..' || /[\\/\0]/.test(name)) {
    throw new Error(`Unsafe single-segment ${fieldName}: ${String(name)}`);
  }
  return name;
}

function isRelativeInside(rel) {
  return rel === '' || (!path.isAbsolute(rel) && rel.split(/[\\/]/)[0] !== '..');
}

function requireAbsolute(value, label) {
  if (typeof value !== 'string' || !path.isAbsolute(value) || value.includes('\0')) {
    throw new Error(`${label} must be an absolute path`);
  }
  return path.resolve(value);
}

function contained(child, root) {
  return child === root || isRelativeInside(path.relative(root, child));
}

function missing(err) {
  return Boolean(err && err.code === 'ENOENT');
}

function boundTarget(dirPath, trustedRoot) {
  const root = requireAbsolute(trustedRoot, 'trustedRoot');
  const target = requireAbsolute(dirPath, 'dirPath');
  if (!contained(target, root)) {
    throw new Error(`Directory ${target} escapes trusted root ${root}`);
  }
  return { root, target };
}

async function ensureSafeDirectory(dirPath, { trustedRoot, create = false } = {}) {
  const { root, target } = boundTarget(dirPath, trustedRoot);
  if (create) await fs.promises.mkdir(target, { recursive: true });
  const st = await fs.promises.stat(target);
  if (!st.isDirectory()) throw new Error(`Not a directory: ${target}`);
  const [realRoot, realDir] = await Promise.all([
    fs.promises.realpath(root),
    fs.promises.realpath(target),
  ]);
  if (!contained(realDir, realRoot)) {
    throw new Error(`Resolved directory escapes trusted root: ${target}`);
  }
  return { dirPath: target, realDir };
}

function ensureSafeDirectorySync(dirPath, { trustedRoot } = {}) {
  const { root, target } = boundTarget(dirPath, trustedRoot);
  const st = fs.statSync(target);
  if (!st.isDirectory()) throw new Error(`Not a directory: ${target}`);
  const realRoot = fs.realpathSync(root);
  const realDir = fs.realpathSync(target);
  if (!contained(realDir, realRoot)) {
    throw new Error(`Resolved directory escapes trusted root: ${target}`);
  }
  return { dirPath: target, realDir };
}

function parseJsonBytes(buf, size, offset) {
  if (offset !== size) throw new Error('JSON file changed size during read');
  return JSON.parse(buf.toString('utf8'));
}

async function safeReadJsonSingleFd(dirPath, filename, { trustedRoot, maxBytes = 64 * 1024 } = {}) {
  const { realDir } = await ensureSafeDirectory(dirPath, { trustedRoot, create: false });
  const target = path.join(realDir, validateSingleSegmentName(filename, 'json filename'));
  const lst = await fs.promises.lstat(target);
  if (lst.isSymbolicLink() || !lst.isFile()) {
    throw new Error('Request file is missing, empty, or exceeds size limit');
  }
  const handle = await fs.promises.open(target, 'r');
  try {
    const st = await handle.stat();
    if (!st.isFile() || st.size <= 0 || st.size > maxBytes) {
      throw new Error('Request file is missing, empty, or exceeds size limit');
    }
    const buf = Buffer.allocUnsafe(st.size);
    let offset = 0;
    while (offset < st.size) {
      const { bytesRead } = await handle.read(buf, offset, st.size - offset, offset);
      if (bytesRead <= 0) break;
      offset += bytesRead;
    }
    return parseJsonBytes(buf, st.size, offset);
  } finally {
    await handle.close();
  }
}

function safeReadJsonSingleFdSync(dirPath, filename, { trustedRoot, maxBytes = 64 * 1024 } = {}) {
  const { realDir } = ensureSafeDirectorySync(dirPath, { trustedRoot });
  const target = path.join(realDir, validateSingleSegmentName(filename, 'json filename'));
  const lst = fs.lstatSync(target);
  if (lst.isSymbolicLink() || !lst.isFile()) {
    throw new Error('JSON file is missing, empty, or exceeds size limit');
  }
  const fd = fs.openSync(target, 'r');
  try {
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size <= 0 || st.size > maxBytes) {
      throw new Error('JSON file is missing, empty, or exceeds size limit');
    }
    const buf = Buffer.allocUnsafe(st.size);
    let offset = 0;
    while (offset < st.size) {
      const bytesRead = fs.readSync(fd, buf, offset, st.size - offset, offset);
      if (bytesRead <= 0) break;
      offset += bytesRead;
    }
    return parseJsonBytes(buf, st.size, offset);
  } finally {
    fs.closeSync(fd);
  }
}

async function safeAtomicWrite(
  targetPath,
  bytes,
  { trustedRoot, createDir = true, tempPrefix = null, allowOverwrite = true, fileSystem = fs.promises } = {},
) {
  const filename = validateSingleSegmentName(path.basename(targetPath), 'target filename');
  const { realDir } = await ensureSafeDirectory(path.dirname(targetPath), { trustedRoot, create: createDir });
  const realTarget = path.join(realDir, filename);
  try {
    const existing = await fs.promises.lstat(realTarget);
    if (existing.isSymbolicLink() || !existing.isFile()) {
      throw new Error(`Refusing to overwrite symlink or non-regular file: ${realTarget}`);
    }
  } catch (err) {
    if (!missing(err)) throw err;
  }
  const temporary = path.join(realDir, `.${tempPrefix || filename}.${randomBytes(16).toString('hex')}.tmp`);
  let handle;
  let created = false;
  try {
    handle = await fileSystem.open(temporary, 'wx', 0o600);
    created = true;
    await handle.writeFile(bytes);
    await handle.sync();
    await handle.close();
    handle = null;
    if (!allowOverwrite) {
      await fileSystem.link(temporary, realTarget);
      await fileSystem.unlink(temporary).catch(() => {});
      created = false;
      return;
    }
    await fileSystem.rename(temporary, realTarget);
    created = false;
  } finally {
    if (handle) await handle.close();
    if (created) await fileSystem.unlink(temporary).catch(() => {});
  }
}

async function safeClaimExclusiveFile(dirPath, filename, bytes, { trustedRoot } = {}) {
  const { realDir } = await ensureSafeDirectory(dirPath, { trustedRoot, create: true });
  let handle;
  try {
    handle = await fs.promises.open(
      path.join(realDir, validateSingleSegmentName(filename, 'claim filename')),
      'wx',
      0o600,
    );
    await handle.writeFile(bytes);
    await handle.sync();
    return true;
  } catch (err) {
    if (err && err.code === 'EEXIST') return false;
    throw err;
  } finally {
    if (handle) await handle.close();
  }
}

async function safeRemoveFile(targetPath, { trustedRoot } = {}) {
  const { realDir } = await ensureSafeDirectory(path.dirname(targetPath), { trustedRoot, create: false });
  const realTarget = path.join(realDir, validateSingleSegmentName(path.basename(targetPath), 'remove filename'));
  try {
    const st = await fs.promises.lstat(realTarget);
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new Error(`Refusing to remove symlink or non-regular file: ${realTarget}`);
    }
    await fs.promises.unlink(realTarget);
  } catch (err) {
    if (!missing(err)) throw err;
  }
}

function safeRemoveFileSync(targetPath, { trustedRoot } = {}) {
  try {
    const { realDir } = ensureSafeDirectorySync(path.dirname(targetPath), { trustedRoot });
    const realTarget = path.join(realDir, validateSingleSegmentName(path.basename(targetPath), 'remove filename'));
    const st = fs.lstatSync(realTarget);
    if (!st.isSymbolicLink() && st.isFile()) fs.unlinkSync(realTarget);
  } catch (_) {
    /* Best-effort cleanup of a file this process owns. */
  }
}

module.exports = {
  ensureSafeDirectory,
  ensureSafeDirectorySync,
  isRelativeInside,
  safeAtomicWrite,
  safeClaimExclusiveFile,
  safeReadJsonSingleFd,
  safeReadJsonSingleFdSync,
  safeRemoveFile,
  safeRemoveFileSync,
  validateSingleSegmentName,
};
