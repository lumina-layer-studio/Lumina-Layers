import { test } from 'node:test';
import assert from 'node:assert/strict';
import { newNativeHelp } from './agent-ui-rules.mjs';

test('new or changed native title controls are rejected', () => {
  for (const after of ['<button title="Help"/>', '<input title={t("help")}/>', '<div title={tip} />']) assert.equal(newNativeHelp('',after).length,1);
  assert.equal(newNativeHelp('<button title={tip}/>', '<button title={changed}/>').length,1);
});
test('shared help, SVG title elements and unchanged legacy nodes are accepted', () => {
  for (const source of ['<HelpDot title={tip}/>', '<svg><title>{tip}</title></svg>', '<button aria-label={tip}/>']) assert.equal(newNativeHelp('',source).length,0);
  assert.equal(newNativeHelp('<button title={tip}/>', '// formatting\n<button title = {tip} />').length,0);
});
test('duplicating an old native title cannot consume the same exception twice', () => {
  const old='<button title={tip}/>';
  assert.equal(newNativeHelp(old, `<>${old}${old}</>`).length,1);
});
