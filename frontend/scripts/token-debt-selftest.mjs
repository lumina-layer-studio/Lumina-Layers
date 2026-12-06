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
