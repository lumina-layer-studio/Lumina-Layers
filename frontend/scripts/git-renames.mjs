import { execFileSync } from 'node:child_process';

// NUL-separated records preserve spaces, tabs and newlines in tracked paths.
export function renamedPaths(root, base, head = null) {
  const fields = execFileSync('git', ['diff', '--find-renames', '--name-status', '-z', base, ...(head ? [head] : []), '--'],
    { cwd: root, encoding: 'utf8' }).split('\0');
  const previous = new Map();
  for (let i = 0; i < fields.length && fields[i];) {
    const status = fields[i++];
    const oldPath = fields[i++];
    if (/^[RC]/.test(status)) {
      const newPath = fields[i++];
      if (status.startsWith('R')) previous.set(newPath, oldPath);
    }
  }
  return previous;
}
