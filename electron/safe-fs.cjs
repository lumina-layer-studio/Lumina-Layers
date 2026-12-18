const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

function validateSingleSegmentName(name, fieldName = 'filename') {
  if (
    typeof name !== 'string' ||
    !name ||
    name === '.' ||
    name === '..' ||
    name.includes('/') ||
    name.includes('\\') ||
    name.includes('\0')
  ) {
    throw new Error(`Unsafe single-segment ${fieldName}: ${String(name)}`);
  }
  return name;
}

function statIdentity(st) {
  return `${st.dev}:${st.ino}`;
}

function isRelativeInside(rel) {
  if (rel === '') return true;
  if (path.isAbsolute(rel)) return false;
  const parts = rel.split(/[\\/]/);
  return parts[0] !== '..';
}

function isInsideRealRoot(candidateReal, rootReal) {
  const rel = path.relative(rootReal, candidateReal);
  return isRelativeInside(rel);
}

/**
 * Verify (and optionally create component-by-component) that `dirPath` and every
 * ancestor from `trustedRoot` to `dirPath` is a real, non-symlink/non-junction directory
 * whose `(dev, ino)` identity has not changed since first observed in `dirIdentities`.
 */
async function ensureSafeDirectory(
  dirPath,
  { trustedRoot, dirIdentities = null, create = false } = {},
) {
  if (typeof trustedRoot !== 'string' || !path.isAbsolute(trustedRoot) || trustedRoot.includes('\0')) {
    throw new Error('trustedRoot must be an absolute path');
  }
  if (typeof dirPath !== 'string' || !path.isAbsolute(dirPath) || dirPath.includes('\0')) {
    throw new Error('dirPath must be an absolute path');
  }

  const rootNorm = path.resolve(trustedRoot);
  const targetNorm = path.resolve(dirPath);
  const rel = path.relative(rootNorm, targetNorm);
  if (!isRelativeInside(rel)) {
    throw new Error(`Directory ${targetNorm} escapes trusted root ${rootNorm}`);
  }

  // Verify or create trustedRoot itself (must not be a symlink/junction)
  let rootStat;
  try {
    rootStat = await fs.promises.lstat(rootNorm);
  } catch (err) {
    if (err && err.code === 'ENOENT' && create) {
      await fs.promises.mkdir(rootNorm, { recursive: true });
      rootStat = await fs.promises.lstat(rootNorm);
    } else {
      throw err;
    }
  }
  if (rootStat.isSymbolicLink() || !rootStat.isDirectory()) {
    throw new Error(`Trusted root is symlinked or not a directory: ${rootNorm}`);
  }
  const realRoot = await fs.promises.realpath(rootNorm);
  const rootId = statIdentity(rootStat);
  if (dirIdentities instanceof Map) {
    const bound = dirIdentities.get(rootNorm);
    if (bound && bound !== rootId) {
      throw new Error(`Trusted root directory identity changed: ${rootNorm}`);
    }
    dirIdentities.set(rootNorm, rootId);
  }

  let current = rootNorm;
  const parts = rel ? rel.split(/[\\/]/).filter(Boolean) : [];
  for (const part of parts) {
    validateSingleSegmentName(part, 'directory component');
    current = path.join(current, part);
    let st;
    try {
      st = await fs.promises.lstat(current);
    } catch (err) {
      if (err && err.code === 'ENOENT' && create) {
        try {
          await fs.promises.mkdir(current);
        } catch (mkErr) {
          if (!mkErr || mkErr.code !== 'EEXIST') throw mkErr;
        }
        st = await fs.promises.lstat(current);
      } else {
        throw err;
      }
    }
    if (st.isSymbolicLink() || !st.isDirectory()) {
      throw new Error(`Untrusted symlink/junction or non-directory component: ${current}`);
    }
    const realCurrent = await fs.promises.realpath(current);
    if (!isInsideRealRoot(realCurrent, realRoot)) {
      throw new Error(`Directory component resolves outside trusted root: ${current}`);
    }
    const curId = statIdentity(st);
    if (dirIdentities instanceof Map) {
      const bound = dirIdentities.get(current);
      if (bound && bound !== curId) {
        throw new Error(`Directory identity changed after initialization: ${current}`);
      }
      dirIdentities.set(current, curId);
    }
  }

  const finalStat = await fs.promises.lstat(targetNorm);
  if (finalStat.isSymbolicLink() || !finalStat.isDirectory()) {
    throw new Error(`Target directory is symlinked or invalid: ${targetNorm}`);
  }
  const realDir = await fs.promises.realpath(targetNorm);
  if (!isInsideRealRoot(realDir, realRoot)) {
    throw new Error(`Resolved directory escapes trusted root: ${targetNorm}`);
  }
  const finalId = statIdentity(finalStat);
  if (dirIdentities instanceof Map) {
    const bound = dirIdentities.get(targetNorm);
    if (bound && bound !== finalId) {
      throw new Error(`Directory identity changed after initialization: ${targetNorm}`);
    }
    dirIdentities.set(targetNorm, finalId);
  }
  return { dirPath: targetNorm, realDir, identity: finalId };
}

async function assertTargetNotSymlink(targetPath) {
  try {
    const st = await fs.promises.lstat(targetPath);
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new Error(`Refusing to overwrite symlink or non-regular file: ${targetPath}`);
    }
  } catch (err) {
    if (err && err.code === 'ENOENT') return;
    throw err;
  }
}

async function safeAtomicWrite(
  targetPath,
  bytes,
  { trustedRoot, dirIdentities = null, createDir = true, tempPrefix = null } = {},
) {
  const filename = validateSingleSegmentName(path.basename(targetPath), 'target filename');
  const dirPath = path.dirname(targetPath);
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: createDir,
  });
  const realTarget = path.join(realDir, filename);
  await assertTargetNotSymlink(realTarget);

  const tmpName = tempPrefix
    ? `.${tempPrefix}.${randomUUID()}.tmp`
    : `.${filename}.${randomUUID()}.tmp`;
  const temporary = path.join(realDir, tmpName);
  let handle;
  let created = false;
  try {
    handle = await fs.promises.open(temporary, 'wx', 0o600);
    created = true;
    await handle.writeFile(bytes);
    await handle.sync();
    await handle.close();
    handle = null;

    // Re-verify parent directory identity and target before rename
    await ensureSafeDirectory(dirPath, { trustedRoot, dirIdentities, create: false });
    await assertTargetNotSymlink(realTarget);
    await fs.promises.rename(temporary, realTarget);
    created = false;
  } finally {
    if (handle) await handle.close();
    if (created) await fs.promises.rm(temporary, { force: true }).catch(() => {});
  }
}

async function safeReadJsonSingleFd(
  dirPath,
  filename,
  { trustedRoot, dirIdentities = null, maxBytes = 64 * 1024 } = {},
) {
  const safeName = validateSingleSegmentName(filename, 'json filename');
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: false,
  });
  const target = path.join(realDir, safeName);
  const flags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0);
  const handle = await fs.promises.open(target, flags);
  try {
    const st = await handle.stat();
    if (!st.isFile() || st.size <= 0 || st.size > maxBytes) {
      throw new Error('Request file is missing, empty, or exceeds size limit');
    }
    const lst = await fs.promises.lstat(target);
    if (lst.isSymbolicLink() || (st.ino && lst.ino && statIdentity(st) !== statIdentity(lst))) {
      throw new Error('File identity changed during read');
    }
    const buf = Buffer.allocUnsafe(st.size);
    let offset = 0;
    while (offset < st.size) {
      const { bytesRead } = await handle.read(buf, offset, st.size - offset, offset);
      if (bytesRead <= 0) break;
      offset += bytesRead;
    }
    if (offset !== st.size) {
      throw new Error('Request file changed size during read');
    }
    return JSON.parse(buf.toString('utf8'));
  } finally {
    await handle.close();
  }
}

async function safeClaimExclusiveFile(
  dirPath,
  filename,
  bytes,
  { trustedRoot, dirIdentities = null } = {},
) {
  const safeName = validateSingleSegmentName(filename, 'claim filename');
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: true,
  });
  const target = path.join(realDir, safeName);
  let handle;
  try {
    handle = await fs.promises.open(target, 'wx', 0o600);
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

async function safeRemoveFile(targetPath, { trustedRoot, dirIdentities = null } = {}) {
  const filename = validateSingleSegmentName(path.basename(targetPath), 'remove filename');
  const dirPath = path.dirname(targetPath);
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: false,
  });
  const realTarget = path.join(realDir, filename);
  try {
    const st = await fs.promises.lstat(realTarget);
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new Error(`Refusing to remove symlink or non-regular file: ${realTarget}`);
    }
    await fs.promises.unlink(realTarget);
  } catch (err) {
    if (err && err.code === 'ENOENT') return;
    throw err;
  }
}

function safeRemoveFileSync(targetPath, { trustedRoot, dirIdentities = null } = {}) {
  try {
    const filename = validateSingleSegmentName(path.basename(targetPath), 'remove filename');
    const rootNorm = path.resolve(trustedRoot);
    const dirNorm = path.resolve(path.dirname(targetPath));
    const rel = path.relative(rootNorm, dirNorm);
    if (!isRelativeInside(rel)) return;
    const rootStat = fs.lstatSync(rootNorm);
    if (rootStat.isSymbolicLink() || !rootStat.isDirectory()) return;
    if (dirIdentities instanceof Map) {
      const boundRoot = dirIdentities.get(rootNorm);
      if (boundRoot && boundRoot !== statIdentity(rootStat)) return;
    }
    const dirStat = fs.lstatSync(dirNorm);
    if (dirStat.isSymbolicLink() || !dirStat.isDirectory()) return;
    if (dirIdentities instanceof Map) {
      const boundDir = dirIdentities.get(dirNorm);
      if (boundDir && boundDir !== statIdentity(dirStat)) return;
    }
    const realRoot = fs.realpathSync(rootNorm);
    const realDir = fs.realpathSync(dirNorm);
    if (!isInsideRealRoot(realDir, realRoot)) return;
    const realTarget = path.join(realDir, filename);
    const st = fs.lstatSync(realTarget);
    if (st.isSymbolicLink() || !st.isFile()) return;
    fs.unlinkSync(realTarget);
  } catch (_) {
    // Best-effort safe cleanup
  }
}

module.exports = {
  ensureSafeDirectory,
  isRelativeInside,
  safeAtomicWrite,
  safeClaimExclusiveFile,
  safeReadJsonSingleFd,
  safeRemoveFile,
  safeRemoveFileSync,
  statIdentity,
  validateSingleSegmentName,
};
