const fs = require('node:fs');
const path = require('node:path');
const { randomBytes, randomUUID } = require('node:crypto');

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

function resolveTrustedAnchorRoot(trustedRoot, env = process.env) {
  const rootNorm = path.resolve(trustedRoot);
  if (env && typeof env.LUMINA_MANAGED_USER_DATA === 'string' && env.LUMINA_MANAGED_USER_DATA.trim()) {
    const managedRaw = env.LUMINA_MANAGED_USER_DATA.trim();
    if (path.isAbsolute(managedRaw)) {
      const managedNorm = path.resolve(managedRaw);
      if (isRelativeInside(path.relative(managedNorm, rootNorm))) {
        return managedNorm;
      }
    }
  }
  const parent = path.dirname(rootNorm);
  const grandparent = path.dirname(parent);
  if (path.basename(parent) === 'library' && grandparent !== parent) {
    return grandparent;
  }
  if ((path.basename(rootNorm) === 'library' || path.basename(rootNorm) === 'projects') && parent !== rootNorm) {
    return parent;
  }
  return rootNorm;
}

async function enforceManagedDirPermissions(dirPath, expectedId = null) {
  if (process.platform === 'win32') return;
  const dirFlags =
    fs.constants.O_RDONLY |
    (fs.constants.O_DIRECTORY || 0) |
    (fs.constants.O_NOFOLLOW || 0);
  const handle = await fs.promises.open(dirPath, dirFlags);
  try {
    let st = await handle.stat();
    if (!st.isDirectory()) {
      throw new Error(`Managed directory is not a real directory: ${dirPath}`);
    }
    if (expectedId !== null && statIdentity(st) !== expectedId) {
      throw new Error(`Managed directory identity changed during permission check: ${dirPath}`);
    }
    if (typeof process.getuid === 'function' && st.uid !== process.getuid()) {
      throw new Error(
        `Managed directory is not owned by current user (uid=${st.uid} != ${process.getuid()}): ${dirPath}`,
      );
    }
    const mode = st.mode & 0o777;
    if ((mode & 0o002) !== 0) {
      throw new Error(
        `Managed directory has unsafe world-writable permissions (0o${mode.toString(8)}): ${dirPath}`,
      );
    }
    if (mode !== 0o700) {
      await handle.chmod(0o700);
      st = await handle.stat();
      if (!st.isDirectory() || (st.mode & 0o777) !== 0o700) {
        throw new Error(
          `Failed to enforce 0700 permissions on managed directory (0o${(st.mode & 0o777).toString(8)}): ${dirPath}`,
        );
      }
    }
  } finally {
    await handle.close();
  }
}

function enforceManagedDirPermissionsSync(dirPath, expectedId = null) {
  if (process.platform === 'win32') return;
  const dirFlags =
    fs.constants.O_RDONLY |
    (fs.constants.O_DIRECTORY || 0) |
    (fs.constants.O_NOFOLLOW || 0);
  const fd = fs.openSync(dirPath, dirFlags);
  try {
    let st = fs.fstatSync(fd);
    if (!st.isDirectory()) {
      throw new Error(`Managed directory is not a real directory: ${dirPath}`);
    }
    if (expectedId !== null && statIdentity(st) !== expectedId) {
      throw new Error(`Managed directory identity changed during permission check: ${dirPath}`);
    }
    if (typeof process.getuid === 'function' && st.uid !== process.getuid()) {
      throw new Error(
        `Managed directory is not owned by current user (uid=${st.uid} != ${process.getuid()}): ${dirPath}`,
      );
    }
    const mode = st.mode & 0o777;
    if ((mode & 0o002) !== 0) {
      throw new Error(
        `Managed directory has unsafe world-writable permissions (0o${mode.toString(8)}): ${dirPath}`,
      );
    }
    if (mode !== 0o700) {
      fs.fchmodSync(fd, 0o700);
      st = fs.fstatSync(fd);
      if (!st.isDirectory() || (st.mode & 0o777) !== 0o700) {
        throw new Error(
          `Failed to enforce 0700 permissions on managed directory (0o${(st.mode & 0o777).toString(8)}): ${dirPath}`,
        );
      }
    }
  } finally {
    fs.closeSync(fd);
  }
}

/**
 * Verify (and optionally create component-by-component) that `dirPath` and every
 * ancestor from the outer trusted anchor (e.g. managed user data root) through
 * `trustedRoot` to `dirPath` is a real, non-symlink/non-junction directory whose
 * `(dev, ino)` identity has not changed since first observed in `dirIdentities`.
 *
 * On POSIX, `trustedRoot` and every managed subdirectory beneath it enforce
 * current-UID ownership and 0700 permissions (rejecting world-writable 0777 dirs
 * and tightening legacy user-owned 0755 dirs via fchmod), matching Python.
 */
async function ensureSafeDirectory(
  dirPath,
  { trustedRoot, dirIdentities = null, create = false, env = process.env } = {},
) {
  if (typeof trustedRoot !== 'string' || !path.isAbsolute(trustedRoot) || trustedRoot.includes('\0')) {
    throw new Error('trustedRoot must be an absolute path');
  }
  if (typeof dirPath !== 'string' || !path.isAbsolute(dirPath) || dirPath.includes('\0')) {
    throw new Error('dirPath must be an absolute path');
  }

  const rootNorm = path.resolve(trustedRoot);
  const targetNorm = path.resolve(dirPath);
  const relFromRoot = path.relative(rootNorm, targetNorm);
  if (!isRelativeInside(relFromRoot)) {
    throw new Error(`Directory ${targetNorm} escapes trusted root ${rootNorm}`);
  }

  const anchorNorm = resolveTrustedAnchorRoot(rootNorm, env);
  const relRootFromAnchor = path.relative(anchorNorm, rootNorm);
  const relFromAnchor = path.relative(anchorNorm, targetNorm);
  if (!isRelativeInside(relRootFromAnchor) || !isRelativeInside(relFromAnchor)) {
    throw new Error(`Directory ${targetNorm} escapes trusted anchor ${anchorNorm}`);
  }
  const rootParts = relRootFromAnchor ? relRootFromAnchor.split(/[\\/]/).filter(Boolean) : [];
  const stopDepth = rootParts.length;
  const anchorIsManaged = stopDepth === 0;

  // Verify or create anchorNorm itself (must not be a symlink/junction)
  let anchorStat;
  try {
    anchorStat = await fs.promises.lstat(anchorNorm);
  } catch (err) {
    if (err && err.code === 'ENOENT' && create) {
      if (anchorIsManaged && process.platform !== 'win32') {
        const parentDir = path.dirname(anchorNorm);
        if (parentDir && parentDir !== anchorNorm) {
          await fs.promises.mkdir(parentDir, { recursive: true });
        }
        try {
          await fs.promises.mkdir(anchorNorm, { mode: 0o700 });
        } catch (mkErr) {
          if (!mkErr || mkErr.code !== 'EEXIST') throw mkErr;
        }
      } else {
        await fs.promises.mkdir(anchorNorm, { recursive: true });
      }
      anchorStat = await fs.promises.lstat(anchorNorm);
    } else {
      throw err;
    }
  }
  if (anchorStat.isSymbolicLink() || !anchorStat.isDirectory()) {
    throw new Error(`Trusted anchor root is symlinked or not a directory: ${anchorNorm}`);
  }
  const realAnchor = await fs.promises.realpath(anchorNorm);
  const anchorId = statIdentity(anchorStat);
  if (anchorIsManaged) {
    await enforceManagedDirPermissions(anchorNorm, anchorId);
  }
  if (dirIdentities instanceof Map) {
    const bound = dirIdentities.get(anchorNorm);
    if (bound && bound !== anchorId) {
      throw new Error(`Trusted anchor directory identity changed: ${anchorNorm}`);
    }
    dirIdentities.set(anchorNorm, anchorId);
  }

  let current = anchorNorm;
  const parts = relFromAnchor ? relFromAnchor.split(/[\\/]/).filter(Boolean) : [];
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    const partIsManaged = i + 1 >= stopDepth;
    validateSingleSegmentName(part, 'directory component');
    current = path.join(current, part);
    let st;
    try {
      st = await fs.promises.lstat(current);
    } catch (err) {
      if (err && err.code === 'ENOENT' && create) {
        try {
          await fs.promises.mkdir(
            current,
            partIsManaged && process.platform !== 'win32' ? { mode: 0o700 } : undefined,
          );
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
    if (!isInsideRealRoot(realCurrent, realAnchor)) {
      throw new Error(`Directory component resolves outside trusted anchor: ${current}`);
    }
    const curId = statIdentity(st);
    if (partIsManaged) {
      await enforceManagedDirPermissions(current, curId);
    }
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
  const realRoot = await fs.promises.realpath(rootNorm);
  const realDir = await fs.promises.realpath(targetNorm);
  if (!isInsideRealRoot(realRoot, realAnchor) || !isInsideRealRoot(realDir, realRoot)) {
    throw new Error(`Resolved directory escapes trusted root: ${targetNorm}`);
  }
  const finalId = statIdentity(finalStat);
  if (process.platform !== 'win32' && fs.constants.O_DIRECTORY) {
    const dirFlags = fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | (fs.constants.O_NOFOLLOW || 0);
    const dirHandle = await fs.promises.open(targetNorm, dirFlags);
    try {
      const fdStat = await dirHandle.stat();
      if (!fdStat.isDirectory() || statIdentity(fdStat) !== finalId) {
        throw new Error(`Directory identity changed during verification: ${targetNorm}`);
      }
    } finally {
      await dirHandle.close();
    }
  }
  if (dirIdentities instanceof Map) {
    const bound = dirIdentities.get(targetNorm);
    if (bound && bound !== finalId) {
      throw new Error(`Directory identity changed after initialization: ${targetNorm}`);
    }
    dirIdentities.set(targetNorm, finalId);
  }
  return { dirPath: targetNorm, realDir, identity: finalId };
}

function ensureSafeDirectorySync(
  dirPath,
  { trustedRoot, dirIdentities = null, env = process.env } = {},
) {
  if (typeof trustedRoot !== 'string' || !path.isAbsolute(trustedRoot) || trustedRoot.includes('\0')) {
    throw new Error('trustedRoot must be an absolute path');
  }
  if (typeof dirPath !== 'string' || !path.isAbsolute(dirPath) || dirPath.includes('\0')) {
    throw new Error('dirPath must be an absolute path');
  }
  const rootNorm = path.resolve(trustedRoot);
  const targetNorm = path.resolve(dirPath);
  const relFromRoot = path.relative(rootNorm, targetNorm);
  if (!isRelativeInside(relFromRoot)) {
    throw new Error(`Directory ${targetNorm} escapes trusted root ${rootNorm}`);
  }
  const anchorNorm = resolveTrustedAnchorRoot(rootNorm, env);
  const relRootFromAnchor = path.relative(anchorNorm, rootNorm);
  const relFromAnchor = path.relative(anchorNorm, targetNorm);
  if (!isRelativeInside(relRootFromAnchor) || !isRelativeInside(relFromAnchor)) {
    throw new Error(`Directory ${targetNorm} escapes trusted anchor ${anchorNorm}`);
  }
  const rootParts = relRootFromAnchor ? relRootFromAnchor.split(/[\\/]/).filter(Boolean) : [];
  const stopDepth = rootParts.length;
  const anchorIsManaged = stopDepth === 0;
  const anchorStat = fs.lstatSync(anchorNorm);
  if (anchorStat.isSymbolicLink() || !anchorStat.isDirectory()) {
    throw new Error(`Trusted anchor root is symlinked or not a directory: ${anchorNorm}`);
  }
  const realAnchor = fs.realpathSync(anchorNorm);
  const anchorId = statIdentity(anchorStat);
  if (anchorIsManaged) {
    enforceManagedDirPermissionsSync(anchorNorm, anchorId);
  }
  if (dirIdentities instanceof Map) {
    const bound = dirIdentities.get(anchorNorm);
    if (bound && bound !== anchorId) {
      throw new Error(`Trusted anchor directory identity changed: ${anchorNorm}`);
    }
    dirIdentities.set(anchorNorm, anchorId);
  }
  let current = anchorNorm;
  const parts = relFromAnchor ? relFromAnchor.split(/[\\/]/).filter(Boolean) : [];
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    const partIsManaged = i + 1 >= stopDepth;
    validateSingleSegmentName(part, 'directory component');
    current = path.join(current, part);
    const st = fs.lstatSync(current);
    if (st.isSymbolicLink() || !st.isDirectory()) {
      throw new Error(`Untrusted symlink/junction or non-directory component: ${current}`);
    }
    const realCurrent = fs.realpathSync(current);
    if (!isInsideRealRoot(realCurrent, realAnchor)) {
      throw new Error(`Directory component resolves outside trusted anchor: ${current}`);
    }
    const curId = statIdentity(st);
    if (partIsManaged) {
      enforceManagedDirPermissionsSync(current, curId);
    }
    if (dirIdentities instanceof Map) {
      const bound = dirIdentities.get(current);
      if (bound && bound !== curId) {
        throw new Error(`Directory identity changed after initialization: ${current}`);
      }
      dirIdentities.set(current, curId);
    }
  }
  const realRoot = fs.realpathSync(rootNorm);
  const realDir = fs.realpathSync(targetNorm);
  if (!isInsideRealRoot(realRoot, realAnchor) || !isInsideRealRoot(realDir, realRoot)) {
    throw new Error(`Resolved directory escapes trusted root: ${targetNorm}`);
  }
  const finalStat = fs.lstatSync(targetNorm);
  return { dirPath: targetNorm, realDir, identity: statIdentity(finalStat) };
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

async function ensurePrivateStagingDir(
  dirPath,
  { trustedRoot, dirIdentities = null, parentDev = null, env = process.env } = {},
) {
  const stagingPath = path.join(dirPath, '.staging');
  if (process.platform !== 'win32') {
    try {
      await fs.promises.mkdir(stagingPath, { mode: 0o700 });
    } catch (err) {
      if (!err || err.code !== 'EEXIST') throw err;
    }
  }
  const { realDir: realStagingDir, identity: stagingId } = await ensureSafeDirectory(stagingPath, {
    trustedRoot,
    dirIdentities,
    create: process.platform === 'win32',
    env,
  });
  if (process.platform !== 'win32') {
    let st = await fs.promises.lstat(realStagingDir);
    if (st.isSymbolicLink() || !st.isDirectory()) {
      throw new Error(`Staging directory is not a real directory: ${realStagingDir}`);
    }
    if (parentDev !== null && st.dev !== parentDev) {
      throw new Error(`Staging directory is on a different volume: ${realStagingDir}`);
    }
    if (typeof process.getuid === 'function' && st.uid !== process.getuid()) {
      throw new Error(`Staging directory is not owned by current user: ${realStagingDir}`);
    }
    if ((st.mode & 0o002) !== 0) {
      throw new Error(
        `Staging directory has unsafe world-writable permissions (0o${(st.mode & 0o777).toString(8)}): ${realStagingDir}`,
      );
    }
    if ((st.mode & 0o777) !== 0o700) {
      await enforceManagedDirPermissions(realStagingDir, stagingId);
    }
  }
  return { stagingPath, realStagingDir, stagingId };
}

async function safeAtomicWrite(
  targetPath,
  bytes,
  {
    trustedRoot,
    dirIdentities = null,
    createDir = true,
    tempPrefix = null,
    allowOverwrite = true,
    env = process.env,
  } = {},
) {
  const filename = validateSingleSegmentName(path.basename(targetPath), 'target filename');
  const dirPath = path.dirname(targetPath);
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: createDir,
    env,
  });
  const parentStat = await fs.promises.lstat(realDir);
  const realTarget = path.join(realDir, filename);
  await assertTargetNotSymlink(realTarget);

  // R8 P0-1: Stage dot-prefixed temp files inside a controlled same-volume 0700 private
  // `.staging` subdirectory so external writers in the shared parent cannot tamper with or
  // swap staged temp entries before publish/cleanup.
  const { stagingPath, realStagingDir } = await ensurePrivateStagingDir(dirPath, {
    trustedRoot,
    dirIdentities,
    parentDev: parentStat.dev,
    env,
  });

  const entropy = randomBytes(16).toString('hex');
  const tmpName = tempPrefix
    ? `.${tempPrefix}.${entropy}.tmp`
    : `.${filename}.${entropy}.tmp`;
  const temporary = path.join(realStagingDir, tmpName);
  const exclFlags =
    fs.constants.O_CREAT |
    fs.constants.O_EXCL |
    fs.constants.O_WRONLY |
    (fs.constants.O_NOFOLLOW || 0);
  let handle;
  let created = false;
  let tmpIdentity = null;
  try {
    // P1-2: Always write and fsync into a dot-prefixed temp file inside `.staging` first so
    // readers scanning final filenames (e.g. pending <opId>.json) never observe a 0-byte or
    // partial record.
    handle = await fs.promises.open(temporary, exclFlags, 0o600);
    created = true;
    tmpIdentity = statIdentity(await handle.stat());
    await handle.writeFile(bytes);
    await handle.sync();
    await handle.close();
    handle = null;

    // Re-verify parent directory, private staging directory, temp file identity, and target before publish
    await ensureSafeDirectory(dirPath, { trustedRoot, dirIdentities, create: false, env });
    await ensurePrivateStagingDir(dirPath, {
      trustedRoot,
      dirIdentities,
      parentDev: parentStat.dev,
      env,
    });
    const tmpStat = await fs.promises.lstat(temporary);
    if (tmpStat.isSymbolicLink() || !tmpStat.isFile() || statIdentity(tmpStat) !== tmpIdentity) {
      throw new Error(`Temporary file identity changed before publish: ${temporary}`);
    }
    await assertTargetNotSymlink(realTarget);
    if (!allowOverwrite) {
      // Non-overwriting atomic publish: fails with EEXIST if target already exists,
      // and makes the complete, fsynced payload visible in one atomic directory-entry link.
      // R8 P1-2: Successful `link(temporary, realTarget)` IS the official publish completion
      // point. Never `lstat(realTarget)` afterward: a concurrent consumer (such as Python
      // `reconcile_pending()`) may legitimately consume and remove `realTarget` immediately,
      // which would otherwise cause a false ENOENT failure after successful delivery!
      await fs.promises.link(temporary, realTarget);
      // Best-effort verified cleanup of our own staged temp link inside `.staging`
      await safeRemoveFile(path.join(stagingPath, tmpName), {
        trustedRoot,
        dirIdentities,
        expectedFileIdentity: tmpIdentity,
        env,
      }).catch(() => {});
      created = false;
      return;
    }
    await fs.promises.rename(temporary, realTarget);
    created = false;
    await ensureSafeDirectory(dirPath, { trustedRoot, dirIdentities, create: false, env });
    const dstStat = await fs.promises.lstat(realTarget);
    if (dstStat.isSymbolicLink() || !dstStat.isFile() || statIdentity(dstStat) !== tmpIdentity) {
      throw new Error(`Destination identity mismatch after rename: ${realTarget}`);
    }
  } finally {
    if (handle) await handle.close();
    if (created) {
      await safeRemoveFile(path.join(stagingPath, tmpName), {
        trustedRoot,
        dirIdentities,
        expectedFileIdentity: tmpIdentity,
        env,
      }).catch(() => {});
    }
  }
}

async function safeReadJsonSingleFd(
  dirPath,
  filename,
  { trustedRoot, dirIdentities = null, maxBytes = 64 * 1024, env = process.env } = {},
) {
  const safeName = validateSingleSegmentName(filename, 'json filename');
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: false,
    env,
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

function safeReadJsonSingleFdSync(
  dirPath,
  filename,
  { trustedRoot, dirIdentities = null, maxBytes = 64 * 1024, env = process.env } = {},
) {
  const safeName = validateSingleSegmentName(filename, 'json filename');
  const { realDir } = ensureSafeDirectorySync(dirPath, {
    trustedRoot,
    dirIdentities,
    env,
  });
  const target = path.join(realDir, safeName);
  const flags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0);
  const fd = fs.openSync(target, flags);
  try {
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size <= 0 || st.size > maxBytes) {
      throw new Error('JSON file is missing, empty, or exceeds size limit');
    }
    const lst = fs.lstatSync(target);
    if (lst.isSymbolicLink() || (st.ino && lst.ino && statIdentity(st) !== statIdentity(lst))) {
      throw new Error('File identity changed during read');
    }
    const buf = Buffer.allocUnsafe(st.size);
    let offset = 0;
    while (offset < st.size) {
      const bytesRead = fs.readSync(fd, buf, offset, st.size - offset, offset);
      if (bytesRead <= 0) break;
      offset += bytesRead;
    }
    if (offset !== st.size) {
      throw new Error('JSON file changed size during read');
    }
    return JSON.parse(buf.toString('utf8'));
  } finally {
    fs.closeSync(fd);
  }
}

async function safeClaimExclusiveFile(
  dirPath,
  filename,
  bytes,
  { trustedRoot, dirIdentities = null, env = process.env } = {},
) {
  const safeName = validateSingleSegmentName(filename, 'claim filename');
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: true,
    env,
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

async function safeRemoveFile(
  targetPath,
  { trustedRoot, dirIdentities = null, expectedFileIdentity = null, env = process.env } = {},
) {
  const filename = validateSingleSegmentName(path.basename(targetPath), 'remove filename');
  const dirPath = path.dirname(targetPath);
  const { realDir } = await ensureSafeDirectory(dirPath, {
    trustedRoot,
    dirIdentities,
    create: false,
    env,
  });
  const realTarget = path.join(realDir, filename);
  try {
    const st = await fs.promises.lstat(realTarget);
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new Error(`Refusing to remove symlink or non-regular file: ${realTarget}`);
    }
    if (expectedFileIdentity && statIdentity(st) !== expectedFileIdentity) {
      throw new Error(`Refusing to remove replaced file: ${realTarget}`);
    }
    await fs.promises.unlink(realTarget);
  } catch (err) {
    if (err && err.code === 'ENOENT') return;
    throw err;
  }
}

function safeRemoveFileSync(targetPath, { trustedRoot, dirIdentities = null, env = process.env } = {}) {
  try {
    const filename = validateSingleSegmentName(path.basename(targetPath), 'remove filename');
    const dirNorm = path.resolve(path.dirname(targetPath));
    const { realDir } = ensureSafeDirectorySync(dirNorm, { trustedRoot, dirIdentities, env });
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
  ensureSafeDirectorySync,
  isRelativeInside,
  resolveTrustedAnchorRoot,
  safeAtomicWrite,
  safeClaimExclusiveFile,
  safeReadJsonSingleFd,
  safeReadJsonSingleFdSync,
  safeRemoveFile,
  safeRemoveFileSync,
  statIdentity,
  validateSingleSegmentName,
};
