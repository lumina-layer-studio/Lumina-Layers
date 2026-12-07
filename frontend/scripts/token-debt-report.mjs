import { readdirSync, readFileSync, statSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { execFileSync } from "node:child_process"

import { renamedPaths } from './git-renames.mjs'

const SRC_ROOT = join(process.cwd(), "src")

const colorPattern = /(?:bg-white|text-black|#[0-9a-fA-F]{3,8}\b|rgba?\s*\()/g
const textPattern = /<[^>]+>\s*([A-Za-z\u4E00-\u9FFF][^<]*)\s*<\//g

function walk(dir) {
  const files = []
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    const stat = statSync(full)
    if (stat.isDirectory()) {
      if (["__tests__", "i18n", "theme"].includes(entry)) continue
      files.push(...walk(full))
      continue
    }
    if (/\.(ts|tsx)$/.test(entry)) files.push(full)
  }
  return files
}

export function countDebt(contents) {
  return contents.reduce((counts, content) => ({
    colors: counts.colors + [...content.matchAll(colorPattern)].length,
    text: counts.text + [...content.matchAll(textPattern)].length,
  }), { colors: 0, text: 0 })
}

export function debtIncreased(before, after) {
  return after.colors > before.colors || after.text > before.text
}

function committedContents(ref, root, additionalPaths = []) {
  const git = args => execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 })
  const sha = git(['rev-parse', '--verify', `${ref}^{commit}`]).trim()
  const files = git(['ls-tree', '-rz', '--name-only', sha, 'frontend/src']).split('\0').filter(name =>
    /\.(ts|tsx)$/.test(name) && !name.split('/').some(part => ['__tests__', 'i18n', 'theme'].includes(part)))
  return [...new Set([...files, ...additionalPaths])].map(name => git(['show', `${sha}:${name}`]))
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [base, head] = process.argv.slice(2)
  const root = execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim()
  const current = countDebt(head ? committedContents(head, root) : walk(SRC_ROOT).map(file => readFileSync(file, 'utf8')))
  console.log('[token-debt] raw-color-hits=', current.colors)
  console.log('[token-debt] hardcoded-text-hits=', current.text)
  if (base) {
    const renames = renamedPaths(root, base, head)
    const renamedBaselines = [...renames].filter(([name]) => name.startsWith('frontend/src/') && /\.(ts|tsx)$/.test(name) && !name.split('/').some(part => ['__tests__', 'i18n', 'theme'].includes(part))).map(([, oldPath]) => oldPath)
    const previous = countDebt(committedContents(base, root, renamedBaselines))
    console.log('[token-debt] comparison=', JSON.stringify({ previous, current }))
    process.exitCode = debtIncreased(previous, current) ? 1 : 0
  }
}

