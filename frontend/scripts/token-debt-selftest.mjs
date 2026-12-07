import assert from 'node:assert/strict';
import { test } from 'node:test';
import { countDebt, debtIncreased } from './token-debt-report.mjs';

test('the existing metric rejects added literals in either dimension', () => {
  const clean = countDebt(['<div className={tokens.panel}>{t("hello")}</div>']);
  assert.deepEqual(clean, { colors: 0, text: 0 });
  for (const source of ['<div className="bg-white"/>', '<span>Hello</span>', 'const border = "#abc";']) {
    assert.equal(debtIncreased(clean, countDebt([source])), true, source);
  }
  assert.equal(debtIncreased({ colors: 1, text: 0 }, { colors: 0, text: 1 }), true);
});

test('equal or reduced debt is accepted without a frozen numeric allowance', () => {
  const original = countDebt(['<span>Hello</span>', 'const color = "rgb(1,2,3)"']);
  assert.equal(debtIncreased(original, original), false);
  assert.equal(debtIncreased(original, { colors: 0, text: 0 }), false);
});

test('Git rename preserves existing debt and still rejects net additions', async () => {
  const { gitFixture } = await import('./git-guard-fixture.mjs');
  const repo = gitFixture();
  const source = '// retained context\n'.repeat(20) + 'export const View = () => <div className="bg-white">Hello</div>;\n';
  try {
    repo.write('frontend/src/Old name.tsx', source);
    const base = repo.commit();
    repo.git('mv', 'frontend/src/Old name.tsx', 'frontend/src/New name.tsx');
    const check = head => repo.run('./token-debt-report.mjs', [base, ...(head ? [head] : [])], `${repo.root}/frontend`);
    assert.equal(check(null).status, 0);
    assert.equal(check(repo.commit()).status, 0);
    repo.write('frontend/src/New name.tsx', source + 'const extra = "#abc";');
    const result = check(repo.commit());
    assert.equal(result.status, 1, result.stdout + result.stderr);
  } finally { repo.close(); }
});
