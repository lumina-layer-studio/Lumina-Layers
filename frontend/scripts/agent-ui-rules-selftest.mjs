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

test('Git rename preserves legacy titles but rejects added and modified controls', async () => {
  const { gitFixture } = await import('./git-guard-fixture.mjs');
  const repo = gitFixture();
  const source = '// retained context\n'.repeat(20) + 'export const View = () => <button title={tip}/>;\n';
  try {
    repo.write('frontend/src/Old name.tsx', source);
    const base = repo.commit();
    repo.git('mv', 'frontend/src/Old name.tsx', 'frontend/src/New name.tsx');
    const check = head => repo.run('./agent-ui-rules.mjs', ['--root', repo.root, '--base', base, ...(head ? ['--head', head] : [])]);
    assert.equal(check(null).status, 0);
    const renamed = repo.commit();
    assert.equal(check(renamed).status, 0);
    for (const changed of [source.replace('title={tip}', 'title={other}'), source + 'const added = <input title={tip}/>;']) {
      repo.write('frontend/src/New name.tsx', changed);
      const head = repo.commit();
      const result = check(head);
      assert.equal(result.status, 1, result.stdout + result.stderr);
      assert.match(result.stderr, /native_help_title/);
    }
  } finally { repo.close(); }
});
