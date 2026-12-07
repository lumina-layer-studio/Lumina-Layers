import assert from 'node:assert/strict';
import { test } from 'node:test';
import { beijingDate, checkAnnouncements, entriesFromSource } from './announcement-check.mjs';

const text = { zh: '修复显示', en: 'Fixed display' };
const entry = version => ({ version, title: text, sections: [{ category: text, items: [text] }] });
const old = [entry('2026-12-01')];

test('existing history and current Beijing-day insertion are accepted', () => {
  assert.deepEqual(checkAnnouncements([entry('2026-12-07'), ...old], old, '2026-12-07'), []);
  assert.deepEqual(checkAnnouncements(old, old, '2026-12-07'), []);
  assert.equal(beijingDate(new Date('2026-12-06T16:00:00Z')), '2026-12-07');
  assert.equal(beijingDate(new Date('2026-12-06T15:59:59Z')), '2026-12-06');
});

test('invalid dates, future dates, duplicates and ascending history fail', () => {
  for (const versions of [['v1.2.3'], ['2026-02-30'], ['2026-12-08'], ['2026-12-07', '2026-12-07'], ['2026-12-01', '2026-12-07']]) {
    assert.ok(checkAnnouncements(versions.map(entry), old, '2026-12-07').length, versions.join(','));
  }
});

test('missing or blank translations fail at every user-facing level', () => {
  for (const missing of [{ zh: '中文' }, { en: 'English' }, { zh: ' ', en: 'English' }]) {
    for (const level of ['title', 'category', 'item']) {
      const candidate = structuredClone(entry('2026-12-07'));
      if (level === 'title') candidate.title = missing;
      else if (level === 'category') candidate.sections[0].category = missing;
      else candidate.sections[0].items[0] = missing;
      assert.ok(checkAnnouncements([candidate], old, '2026-12-07').length, level);
    }
  }
});

test('AST reads actual data and refuses executable replacements without executing them', () => {
  const data = [entry('2026-12-07')];
  assert.deepEqual(entriesFromSource(`export const ANNOUNCEMENTS: unknown[] = ${JSON.stringify(data)};`), data);
  assert.throws(() => entriesFromSource('export const ANNOUNCEMENTS = dangerous();'));
  assert.throws(() => entriesFromSource('export const ANNOUNCEMENTS = [...other];'));
});

test('new copy rejects explicit internal references, emoji and exclamation stacks', () => {
  for (const copy of ['Fixed FileRegistry', 'Updated endpoint', 'PR #123', 'Done 🎉', 'Done 🇨🇳', 'Done!!']) {
    const candidate = entry('2026-12-07');
    candidate.title = { zh: '修复显示', en: copy };
    assert.ok(checkAnnouncements([candidate], old, '2026-12-07').length, copy);
    assert.deepEqual(checkAnnouncements([candidate], [candidate], '2026-12-07'), []);
  }
});

// Exercise the exact CLI used by pull_request merge refs and main pushes.
test('publication survives a later feature commit, merge ref and main push', async () => {
  const { gitFixture } = await import('./git-guard-fixture.mjs');
  const repo = gitFixture();
  const filename = 'frontend/src/data/announcements.ts';
  const write = entries => repo.write(filename, `export const ANNOUNCEMENTS = ${JSON.stringify(entries)};`);
  const check = (base, head) => {
    const result = repo.run('./announcement-check.mjs', [base, head, repo.root]);
    assert.equal(result.status, 0, result.stdout + result.stderr);
  };
  try {
    write(old);
    const base = repo.commit();
    repo.git('checkout', '-b', 'feature');
    write([entry('2026-12-02'), ...old]);
    const feature = repo.commit('2026-12-02T12:00:00Z');
    check(base, feature);
    repo.write('note.txt', 'unrelated feature change');
    const later = repo.commit('2026-12-03T12:00:00Z');
    check(base, later);
    repo.git('checkout', 'main');
    repo.write('main.txt', 'unrelated main change');
    const beforePush = repo.commit('2026-12-03T12:00:00Z');
    repo.git('merge', '--no-ff', '--no-commit', 'feature');
    const merge = repo.commit('2026-12-03T13:00:00Z');
    check(beforePush, merge);
    check(base, merge);
    repo.write('after.txt', 'later main push');
    const afterPush = repo.commit('2026-12-04T12:00:00Z');
    check(merge, afterPush);
    check(base, afterPush);
  } finally { repo.close(); }
});
