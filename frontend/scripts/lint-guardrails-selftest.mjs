import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Linter } from 'eslint';
import configs from '../eslint.config.js';

const plugin = configs.find(config => config.plugins?.lumina).plugins.lumina;
const rules = configs.find(config => config.rules?.['lumina/no-hardcoded-ui-text']).rules;
const lint = source => new Linter().verify(source, {
  languageOptions: { ecmaVersion: 'latest', sourceType: 'module', parserOptions: { ecmaFeatures: { jsx: true } } },
  plugins: { lumina: plugin },
  rules,
});

test('ordinary literal UI copy is a blocking diagnostic', () => {
  for (const source of [
    '<span>Hello</span>', '<input aria-label="Search" />',
    '<input placeholder="Search" />', '<img alt="Preview" />',
  ]) {
    assert.ok(lint(source).some(message => message.ruleId === 'lumina/no-hardcoded-ui-text' && message.severity === 2), source);
  }
});

test('literal UI colors are blocking, including static template and style values', () => {
  for (const source of [
    '<div className="bg-white" />', '<div style={{ color: "#123456" }} />',
    '<div className={`bg-white`} />', '<div style={{ color: `rgb(1,2,3)` }} />',
  ]) {
    assert.ok(lint(source).some(message => message.ruleId === 'lumina/no-raw-ui-colors' && message.severity === 2), source);
  }
});

test('translation calls, semantic tokens, dynamic data, and whitespace are accepted', () => {
  for (const source of [
    '<button aria-label={t("close")}>{t("close")}</button>',
    '<div className="bg-[var(--surface-panel)]" />',
    '<div style={{ color: "var(--text-primary)" }} />',
    '<span>{resource.name} {resource.rgb}</span>', '<span> </span>',
  ]) assert.deepEqual(lint(source), [], source);
});
