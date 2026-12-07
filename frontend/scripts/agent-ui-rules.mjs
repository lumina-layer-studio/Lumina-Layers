import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import ts from 'typescript';
import { renamedPaths } from './git-renames.mjs';

export function nativeHelpAttributes(source) {
  const ast = ts.createSourceFile('component.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const printer = ts.createPrinter({ removeComments: true });
  const found = [];
  function visit(node) {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const tag = node.tagName.getText(ast);
      if (/^[a-z]/.test(tag) && node.attributes.properties.some(p => ts.isJsxAttribute(p) && p.name.getText(ast) === 'title')) {
        found.push(printer.printNode(ts.EmitHint.Unspecified, node, ast));
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(ast);
  return found;
}

export function newNativeHelp(before, after) {
  const old = new Map();
  for (const item of nativeHelpAttributes(before)) old.set(item, (old.get(item) ?? 0) + 1);
  return nativeHelpAttributes(after).filter(item => {
    const count = old.get(item) ?? 0;
    if (count) { old.set(item, count - 1); return false; }
    return true;
  });
}

export function main(args = process.argv.slice(2)) {
  const option = (name, fallback) => args.includes(name) ? args[args.indexOf(name) + 1] : fallback;
  const root = path.resolve(option('--root', path.resolve(import.meta.dirname, '../..')));
  const base = option('--base', 'HEAD');
  const head = option('--head', null);
  const git = (...argv) => execFileSync('git', ['-C', root, ...argv], { encoding: 'utf8' });
  const oldPaths = new Set(git('ls-tree', '-rz', '--name-only', base).split('\0'));
  const paths = head ? git('ls-tree', '-rz', '--name-only', head).split('\0') : git('ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0');
  const renames = renamedPaths(root, base, head);
  let failures = 0;
  for (const file of new Set(paths.filter(p => p.startsWith('frontend/src/') && /\.[jt]sx$/.test(p)))) {
    if (!head && !fs.existsSync(path.join(root, file))) continue;
    const oldPath = renames.get(file) ?? file;
    const before = oldPaths.has(oldPath) ? git('show', `${base}:${oldPath}`) : '';
    const after = head ? git('show', `${head}:${file}`) : fs.readFileSync(path.join(root, file), 'utf8');
    const added = newNativeHelp(before, after);
    for (const node of added) console.error(`${file}: native_help_title: Use shared help components for new or modified native title controls: ${node.slice(0, 160)}`);
    failures += added.length;
  }
  console.log(`Prospective native help: ${failures} violations`);
  return failures ? 1 : 0;
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) process.exitCode = main();
