import fs from 'node:fs';
import os from 'node:os';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { execFileSync, spawnSync } from 'node:child_process';

export function gitFixture() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'lumina-guard-'));
  const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8' }).trim();
  git('init', '-b', 'main');
  git('config', 'user.name', 'Fixture');
  git('config', 'user.email', 'fixture@example.invalid');
  const write = (name, source) => {
    fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
    fs.writeFileSync(path.join(root, name), source);
  };
  const commit = (date = '2026-12-01T12:00:00Z') => {
    git('add', '.');
    execFileSync('git', ['commit', '-qm', 'test: fixture'], {
      cwd: root, env: { ...process.env, GIT_AUTHOR_DATE: date, GIT_COMMITTER_DATE: date },
    });
    return git('rev-parse', 'HEAD');
  };
  const run = (script, args, cwd = root) => spawnSync(process.execPath,
    [fileURLToPath(new URL(script, import.meta.url)), ...args], { cwd, encoding: 'utf8' });
  return { root, git, write, commit, run, close: () => fs.rmSync(root, { recursive: true, force: true }) };
}
