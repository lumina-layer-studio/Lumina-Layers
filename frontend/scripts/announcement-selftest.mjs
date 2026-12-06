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

test('invalid dates, future dates, backdating, duplicates and ascending history fail', () => {
  for (const versions of [['v1.2.3'], ['2026-02-30'], ['2026-12-08'], ['2026-12-06'], ['2026-12-07', '2026-12-07'], ['2026-12-01', '2026-12-07']]) {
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
