import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
import ts from 'typescript';

export function entriesFromSource(source) {
  const tree = ts.createSourceFile('announcements.ts', source, ts.ScriptTarget.Latest, true);
  function value(node) {
    if (ts.isStringLiteral(node)) return node.text;
    if (ts.isArrayLiteralExpression(node)) return node.elements.map(value);
    if (ts.isObjectLiteralExpression(node)) return Object.fromEntries(node.properties.map(property => {
      if (!ts.isPropertyAssignment(property)) throw new Error('Announcement fields must be explicit data');
      return [property.name.text, value(property.initializer)];
    }));
    throw new Error('Announcements must use literal data');
  }
  for (const statement of tree.statements) {
    if (!ts.isVariableStatement(statement)) continue;
    for (const declaration of statement.declarationList.declarations) {
      if (declaration.name.getText(tree) === 'ANNOUNCEMENTS') return value(declaration.initializer);
    }
  }
  throw new Error('Missing ANNOUNCEMENTS data');
}

export function beijingDate(now = new Date()) {
  return new Date(now.getTime() + 8 * 3600_000).toISOString().slice(0, 10);
}

export function checkAnnouncements(entries, previous, today = beijingDate()) {
  const errors = [];
  const oldVersions = new Set(previous.map(entry => entry.version));
  const strings = value => typeof value === 'string' ? [value] : value && typeof value === 'object' ? Object.values(value).flatMap(strings) : [];
  const oldCopy = new Set(strings(previous));
  const localized = (text, label) => {
    if (!text || typeof text.zh !== 'string' || !text.zh.trim() || typeof text.en !== 'string' || !text.en.trim()) {
      errors.push(`${label}: nonempty zh and en are required`);
    }
    for (const copy of [text?.zh, text?.en]) {
      if (typeof copy !== 'string' || oldCopy.has(copy)) continue;
      if (/[\p{Extended_Pictographic}\p{Regional_Indicator}]|\uFE0F|[!！]{2,}/u.test(copy)) errors.push(`${label}: emoji or repeated exclamation marks`);
      if (/\b(?:FileRegistry|SessionStore|coordinator\.py|S\d{2}|pipeline|hook|store|reducer|mock|stub|schema|endpoint)\b|\b(?:PR|Issue)\s*#?\s*\d+\b|\b[a-f0-9]{40}\b/iu.test(copy)) errors.push(`${label}: internal implementation reference`);
    }
  };
  let last = null;
  for (const entry of entries) {
    const date = entry.version;
    const parsed = /^\d{4}-\d{2}-\d{2}$/.test(date) ? new Date(`${date}T00:00:00Z`) : null;
    if (!parsed || !Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== date) errors.push(`${date}: invalid calendar date`);
    if (date > today) errors.push(`${date}: future announcement`);
    if (last !== null && date >= last) errors.push(`${date}: dates must be unique and descending`);
    if (!oldVersions.has(date) && date !== today) errors.push(`${date}: new entries must use today's Beijing date`);
    localized(entry.title, `${date} title`);
    if (!Array.isArray(entry.sections)) errors.push(`${date}: sections must be an array`);
    else for (const section of entry.sections) {
      localized(section.category, `${date} category`);
      if (!Array.isArray(section.items)) errors.push(`${date}: items must be an array`);
      else for (const item of section.items) localized(item, `${date} item`);
    }
    last = date;
  }
  return errors;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  const root = args[2] ? path.resolve(args[2]) : path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
  const base = args[0] || 'HEAD';
  const filename = 'frontend/src/data/announcements.ts';
  const oldSource = execFileSync('git', ['show', `${base}:${filename}`], { cwd: root, encoding: 'utf8' });
  const source = args[1] ? execFileSync('git', ['show', `${args[1]}:${filename}`], { cwd: root, encoding: 'utf8' }) : fs.readFileSync(path.join(root, filename), 'utf8');
  const now = args[1] ? new Date(execFileSync('git', ['show', '-s', '--format=%cI', args[1]], { cwd: root, encoding: 'utf8' }).trim()) : new Date();
  const errors = checkAnnouncements(entriesFromSource(source), entriesFromSource(oldSource), beijingDate(now));
  for (const error of errors) console.error(error);
  console.log(`Announcement data: ${errors.length} violations`);
  process.exitCode = errors.length ? 1 : 0;
}
