// @vitest-environment node
import { describe, expect, it } from "vitest";
import fs from "node:fs";
import path from "node:path";
import ts from "typescript";

const SRC_ROOT = path.resolve(__dirname, "..");
const DOMAINS_I18N_DIR = path.join(SRC_ROOT, "i18n/domains");

const EXPECTED_DOMAIN_DICTS = [
  "calibration",
  "cloudCatalog",
  "converterAdvanced",
  "lut",
  "materials",
  "settingsTools",
  "workshop",
] as const;

const EXPECTED_DOMAIN_LOADERS = [
  "aboutDialog",
  "announcementDialog",
  "announcementsData",
  "calibration",
  "cloudCatalog",
  "converter3d",
  "converterAdvanced",
  "lut",
  "materials",
  "modelSurface3d",
  "settingsTools",
  "workshop",
] as const;

/**
 * Explicit allowlist for dynamic `+` concatenation inside `t(...)` / `tRuntime(...)`
 * calls (`relativeFile:expressionText`). Keep empty whenever possible by writing
 * full literal keys so static cross-domain guards can verify every translation key.
 */
const ALLOWED_DYNAMIC_CONCAT_CALLS = new Set<string>();

function analyzeSourceForCrossDomainViolations(
  filePath: string,
  sourceText: string,
  rootName: string,
  loadedDicts: ReadonlySet<string>,
  domainDictKeys: ReadonlyMap<string, string>,
): string[] {
  const relFile = path.relative(SRC_ROOT, filePath);
  const sf = ts.createSourceFile(filePath, sourceText, ts.ScriptTarget.Latest, true);
  const violations: string[] = [];

  const checkTemplatePrefix = (head: string, minLen: number) => {
    if (head.length < minLen) return;
    for (const [key, owner] of domainDictKeys.entries()) {
      if (key.startsWith(head) && !loadedDicts.has(owner)) {
        violations.push(
          `[${rootName}] ${relFile} template \`${head}...\` matches "${key}" owned by lazy dict "${owner}"`,
        );
        break;
      }
    }
  };

  const visit = (node: ts.Node) => {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      const owner = domainDictKeys.get(node.text);
      if (owner && !loadedDicts.has(owner)) {
        violations.push(
          `[${rootName}] ${relFile} references "${node.text}" owned by lazy dict "${owner}"`,
        );
      }
    } else if (ts.isTemplateExpression(node)) {
      if (node.head.text.length >= 4 && /[_.-]$/.test(node.head.text)) {
        checkTemplatePrefix(node.head.text, 4);
      }
    } else if (ts.isCallExpression(node)) {
      const fnName = ts.isIdentifier(node.expression) ? node.expression.text : null;
      if ((fnName === "t" || fnName === "tRuntime") && node.arguments.length >= 1) {
        const arg0 = node.arguments[0];
        if (ts.isTemplateExpression(arg0) && !/[_.-]$/.test(arg0.head.text)) {
          checkTemplatePrefix(arg0.head.text, 3);
        } else if (
          ts.isBinaryExpression(arg0) &&
          arg0.operatorToken.kind === ts.SyntaxKind.PlusToken
        ) {
          const exprText = arg0.getText(sf).replace(/\s+/g, " ");
          const allowKey = `${relFile}:${exprText}`;
          if (!ALLOWED_DYNAMIC_CONCAT_CALLS.has(allowKey)) {
            violations.push(
              `[${rootName}] ${relFile} uses dynamic '+' concatenation in ${fnName}(${exprText}); write full literal keys or explicitly allowlist "${allowKey}"`,
            );
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  };

  visit(sf);
  return violations;
}

function resolveRelativeModule(fromFile: string, specifier: string): string | null {
  if (!specifier.startsWith(".")) return null;
  const base = path.resolve(path.dirname(fromFile), specifier);
  const candidates = [
    base,
    `${base}.ts`,
    `${base}.tsx`,
    `${base}.js`,
    `${base}.jsx`,
    path.join(base, "index.ts"),
    path.join(base, "index.tsx"),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return candidate;
    }
  }
  return null;
}

function getRuntimeStaticImports(filePath: string): string[] {
  if (!filePath.endsWith(".ts") && !filePath.endsWith(".tsx")) return [];
  const source = fs.readFileSync(filePath, "utf8");
  const sf = ts.createSourceFile(filePath, source, ts.ScriptTarget.Latest, true);
  const deps: string[] = [];

  const visit = (node: ts.Node) => {
    if (ts.isImportDeclaration(node) && !node.importClause?.isTypeOnly) {
      const ic = node.importClause;
      let hasRuntimeBinding = !ic || Boolean(ic.name);
      if (ic?.namedBindings) {
        if (ts.isNamespaceImport(ic.namedBindings)) {
          hasRuntimeBinding = true;
        } else if (ts.isNamedImports(ic.namedBindings)) {
          if (ic.namedBindings.elements.some((el) => !el.isTypeOnly)) {
            hasRuntimeBinding = true;
          }
        }
      }
      if (hasRuntimeBinding && ts.isStringLiteral(node.moduleSpecifier)) {
        const resolved = resolveRelativeModule(filePath, node.moduleSpecifier.text);
        if (resolved) deps.push(resolved);
      }
    } else if (
      ts.isExportDeclaration(node) &&
      !node.isTypeOnly &&
      node.moduleSpecifier &&
      ts.isStringLiteral(node.moduleSpecifier)
    ) {
      let hasRuntimeExport = true;
      if (node.exportClause && ts.isNamedExports(node.exportClause)) {
        hasRuntimeExport = node.exportClause.elements.some((el) => !el.isTypeOnly);
      }
      if (hasRuntimeExport) {
        const resolved = resolveRelativeModule(filePath, node.moduleSpecifier.text);
        if (resolved) deps.push(resolved);
      }
    }
    ts.forEachChild(node, visit);
  };

  visit(sf);
  return deps;
}

function collectStaticClosure(entryFile: string): Set<string> {
  const visited = new Set<string>();
  const stack = [path.resolve(entryFile)];
  while (stack.length > 0) {
    const current = stack.pop()!;
    if (visited.has(current)) continue;
    visited.add(current);
    for (const dep of getRuntimeStaticImports(current)) {
      if (!visited.has(dep)) stack.push(dep);
    }
  }
  return visited;
}

function collectDictionaryKeysFromFile(filePath: string): Set<string> {
  const sf = ts.createSourceFile(
    filePath,
    fs.readFileSync(filePath, "utf8"),
    ts.ScriptTarget.Latest,
    true,
  );
  const keys = new Set<string>();
  const visit = (node: ts.Node) => {
    if (
      ts.isVariableDeclaration(node) &&
      node.initializer &&
      ts.isObjectLiteralExpression(node.initializer)
    ) {
      for (const prop of node.initializer.properties) {
        if (!ts.isPropertyAssignment(prop)) continue;
        const name = ts.isIdentifier(prop.name)
          ? prop.name.text
          : ts.isStringLiteral(prop.name)
            ? prop.name.text
            : null;
        if (name) keys.add(name);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return keys;
}

function parseDefaultDomainLoaders(): Map<string, { entryFile: string; loadedDicts: Set<string> }> {
  const loaderPath = path.join(SRC_ROOT, "domains/defaultLoaders.ts");
  const sf = ts.createSourceFile(
    loaderPath,
    fs.readFileSync(loaderPath, "utf8"),
    ts.ScriptTarget.Latest,
    true,
  );
  const result = new Map<string, { entryFile: string; loadedDicts: Set<string> }>();

  const collectDynamicImports = (node: ts.Node, out: string[]) => {
    if (
      ts.isCallExpression(node) &&
      node.expression.kind === ts.SyntaxKind.ImportKeyword &&
      node.arguments.length >= 1 &&
      ts.isStringLiteral(node.arguments[0])
    ) {
      out.push(node.arguments[0].text);
    }
    ts.forEachChild(node, (child) => collectDynamicImports(child, out));
  };

  const visit = (node: ts.Node) => {
    if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      node.name.text === "DEFAULT_DOMAIN_LOADERS" &&
      node.initializer &&
      ts.isObjectLiteralExpression(node.initializer)
    ) {
      for (const prop of node.initializer.properties) {
        if (!ts.isPropertyAssignment(prop)) continue;
        const domainName = ts.isIdentifier(prop.name)
          ? prop.name.text
          : ts.isStringLiteral(prop.name)
            ? prop.name.text
            : null;
        if (!domainName) continue;
        const imports: string[] = [];
        collectDynamicImports(prop.initializer, imports);
        let entryFile = "";
        const loadedDicts = new Set<string>();
        for (const spec of imports) {
          const i18nMatch = spec.match(/^\.\.\/i18n\/domains\/([A-Za-z0-9_-]+)$/);
          if (i18nMatch) {
            loadedDicts.add(i18nMatch[1]);
          } else {
            const resolved = resolveRelativeModule(loaderPath, spec);
            if (resolved && !entryFile) entryFile = resolved;
          }
        }
        result.set(domainName, { entryFile, loadedDicts });
      }
    }
    ts.forEachChild(node, visit);
  };

  visit(sf);
  return result;
}

describe("Static cross-domain i18n dictionary guard", () => {
  const domainDictKeys = new Map<string, string>(); // key -> ownerDomain
  const dictByDomain = new Map<string, Set<string>>();

  for (const file of fs.readdirSync(DOMAINS_I18N_DIR)) {
    if (!file.endsWith(".ts")) continue;
    const domain = file.replace(/\.ts$/, "");
    const keys = collectDictionaryKeysFromFile(path.join(DOMAINS_I18N_DIR, file));
    dictByDomain.set(domain, keys);
    for (const key of keys) {
      domainDictKeys.set(key, domain);
    }
  }

  it("keeps core and all 7 domain dictionaries strictly disjoint with zero duplicates", () => {
    expect([...dictByDomain.keys()].sort()).toEqual([...EXPECTED_DOMAIN_DICTS]);

    const coreKeys = collectDictionaryKeysFromFile(path.join(SRC_ROOT, "i18n/translations.ts"));
    const projectKeys = collectDictionaryKeysFromFile(path.join(SRC_ROOT, "i18n/projects.ts"));
    const splashJson = JSON.parse(
      fs.readFileSync(path.resolve(SRC_ROOT, "../../electron/splash-text.json"), "utf8"),
    ) as Record<string, unknown>;
    for (const key of projectKeys) coreKeys.add(key);
    for (const key of Object.keys(splashJson)) coreKeys.add(key);

    const seenAcrossDomains = new Map<string, string>();
    const duplicates: string[] = [];

    for (const [domain, keys] of dictByDomain.entries()) {
      for (const key of keys) {
        if (coreKeys.has(key)) {
          duplicates.push(`core & ${domain}: ${key}`);
        }
        const prevDomain = seenAcrossDomains.get(key);
        if (prevDomain && prevDomain !== domain) {
          duplicates.push(`${prevDomain} & ${domain}: ${key}`);
        }
        seenAcrossDomains.set(key, domain);
      }
    }

    expect(duplicates).toEqual([]);
  });

  it("ensures zero cross-domain i18n key references across Core and every lazy domain static closure", () => {
    const domainLoaders = parseDefaultDomainLoaders();
    expect([...domainLoaders.keys()].sort()).toEqual([...EXPECTED_DOMAIN_LOADERS]);

    const roots: Array<{ name: string; entryFile: string; loadedDicts: Set<string> }> = [
      {
        name: "core",
        entryFile: path.join(SRC_ROOT, "bootstrapApp.tsx"),
        loadedDicts: new Set<string>(),
      },
      ...[...domainLoaders.entries()].map(([name, info]) => ({
        name,
        entryFile: info.entryFile,
        loadedDicts: info.loadedDicts,
      })),
    ];

    const violations: string[] = [];

    for (const root of roots) {
      expect(root.entryFile, `Domain "${root.name}" must resolve to a valid entry file`).toBeTruthy();
      const closure = collectStaticClosure(root.entryFile);

      for (const file of closure) {
        if (!file.endsWith(".ts") && !file.endsWith(".tsx")) continue;
        if (file.includes(`${path.sep}i18n${path.sep}domains${path.sep}`)) continue;
        violations.push(
          ...analyzeSourceForCrossDomainViolations(
            file,
            fs.readFileSync(file, "utf8"),
            root.name,
            root.loadedDicts,
            domainDictKeys,
          ),
        );
      }
    }

    expect(violations).toEqual([]);
  }, 20_000);

  it("catches variable-assigned template prefixes and dynamic '+' key concatenations", () => {
    const fakeFile = path.join(SRC_ROOT, "components/FakeProbe.tsx");
    const sampleSource = [
      `export function Probe({ t, suffix, flag }: { t: (k: string) => string; suffix: string; flag: boolean }) {`,
      `  const indirectTemplateKey = \`lut_details_lab_\${suffix}\`;`,
      `  const prefix = "workshop.backend.downloadEta";`,
      `  return t(indirectTemplateKey) + t(prefix + (flag ? "Seconds" : "Minutes"));`,
      `}`,
    ].join("\n");

    const violations = analyzeSourceForCrossDomainViolations(
      fakeFile,
      sampleSource,
      "core",
      new Set<string>(),
      domainDictKeys,
    );

    expect(violations).toHaveLength(2);
    expect(violations[0]).toContain("lut_details_lab_");
    expect(violations[0]).toContain('lazy dict "lut"');
    expect(violations[1]).toContain("dynamic '+' concatenation");
  });
});
