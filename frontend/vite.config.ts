import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import { cpSync, readFileSync } from 'fs'
import type { IncomingMessage } from 'node:http'
import { FILE_PROXY_TRANSPORT_ERROR_HEADER, resolveApiProxyTarget, resolveDevServerConfig } from './devServerConfig'

const pkg = JSON.parse(readFileSync('./package.json', 'utf-8'))

function isFileDownload(request: IncomingMessage) {
  return request?.method === "GET" && request.url?.startsWith("/api/files/");
}

// https://vite.dev/config/
export default defineConfig({
  define: {
    __LUMINA_VERSION__: JSON.stringify(pkg.version),
  },
  build: {
    copyPublicDir: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("/node_modules/")) {
            if (/\/node_modules\/(react|react-dom|scheduler|zustand)\//.test(id)) return "vendor-react"
            if (/\/node_modules\/(three[^/]*|@react-three|@pmndrs)\//.test(id)) return "vendor-three"
            if (/\/node_modules\/(@radix-ui|@floating-ui|@dnd-kit|@heroicons|framer-motion|motion-[^/]+|react-cropper|cropperjs)\//.test(id)) return "vendor-ui"
            if (/\/node_modules\/(fflate|read-excel-file|qrcode|recharts|d3-[^/]+)\//.test(id)) return "vendor-compute"
            return undefined
          }
          // Keep Vite's preload helper and the domain loader registry in dialog-shared
          // so no chunk ever imports from the hashed thin bootstrap entry.
          if (id.includes("vite/preload-helper"))
            return "dialog-shared"
          // Keep the shared static dependencies of lazy dialogs & domain loader out of the entry.
          if (/\/src\/(i18n\/context|integrations\/electron|hooks\/useDialogFocusTrap|domains\/loaderRegistry|components\/ui\/(Button|CloseButton|Switch))\.tsx?$/.test(id))
            return "dialog-shared"
          // Pure release-notes data: isolate from app shell so UI edits never bust its hash.
          if (/\/src\/data\/announcements\.ts$/.test(id))
            return "announcements-data"
          // Domain-exclusive i18n dictionaries: each becomes its own small chunk so copy edits
          // only invalidate that single domain's i18n chunk + thin entry + HTML.
          const domainI18nMatch = id.match(/\/src\/i18n\/domains\/([A-Za-z0-9_-]+)\.ts$/)
          if (domainI18nMatch)
            return `i18n-${domainI18nMatch[1]}`
        },
      },
    },
  },
  experimental: {
    renderBuiltUrl(filename, { type }) {
      if (type === "public" && filename.startsWith("fonts/")) return "/" + filename
    },
  },
  plugins: [{
    name: "offline-public-resources",
    apply: "build",
    generateBundle(_, bundle) {
      const chunks = Object.values(bundle).filter(
        (item): item is Extract<typeof item, { type: "chunk" }> => item.type === "chunk",
      )
      const entryFiles = new Set(chunks.filter((c) => c.isEntry).map((c) => c.fileName))
      const appShellChunk = chunks.find((c) => c.name === "bootstrapApp")
      if (!appShellChunk) {
        this.error('Required app shell chunk "bootstrapApp" is missing from the production bundle')
      }
      const isolatedChunkNames = new Set([
        "AboutDialog",
        "AnnouncementDialog",
        "announcements-data",
        "converter3d",
        "modelSurface3d",
        "converterAdvanced",
        "materials",
        "calibration",
        "lut",
        "cloudCatalog",
        "workshop",
        "settingsTools",
        "i18n-workshop",
        "i18n-calibration",
        "i18n-lut",
        "i18n-materials",
        "i18n-settingsTools",
        "i18n-converterAdvanced",
        "i18n-cloudCatalog",
      ])
      const presentChunkNames = new Set(chunks.map((c) => c.name))
      for (const requiredName of isolatedChunkNames) {
        if (!presentChunkNames.has(requiredName)) {
          this.error(
            `Required isolated chunk "${requiredName}" is missing from the production bundle`,
          )
        }
      }

      const collectStaticImports = (startFile: string): Set<string> => {
        const visited = new Set<string>()
        const stack = [startFile]
        while (stack.length > 0) {
          const current = stack.pop()!
          const item = bundle[current]
          if (!item || item.type !== "chunk") continue
          for (const imp of item.imports) {
            if (!visited.has(imp)) {
              visited.add(imp)
              stack.push(imp)
            }
          }
        }
        return visited
      }

      // 1. No non-entry chunk may statically depend (directly or transitively) on any entry chunk.
      for (const chunk of chunks) {
        if (chunk.isEntry) continue
        const staticClosure = collectStaticImports(chunk.fileName)
        for (const entryFile of entryFiles) {
          if (staticClosure.has(entryFile)) {
            this.error(
              `Chunk "${chunk.name}" (${chunk.fileName}) must not statically depend on hashed entry "${entryFile}"`,
            )
          }
        }
      }

      // 2. No isolated business domain / dialog / data chunk may statically depend on bootstrapApp.
      if (appShellChunk) {
        const appShellStaticClosure = collectStaticImports(appShellChunk.fileName)
        for (const chunk of chunks) {
          if (!isolatedChunkNames.has(chunk.name)) continue
          const staticClosure = collectStaticImports(chunk.fileName)
          if (staticClosure.has(appShellChunk.fileName)) {
            this.error(
              `Isolated chunk "${chunk.name}" (${chunk.fileName}) must not statically depend on app shell "${appShellChunk.fileName}"`,
            )
          }
          if (appShellStaticClosure.has(chunk.fileName)) {
            this.error(
              `App shell "${appShellChunk.fileName}" must not statically import isolated chunk "${chunk.name}" (${chunk.fileName})`,
            )
          }
        }
      }
    },
    writeBundle({ dir }) {
      // The desktop packager stages public/fonts separately, including licenses.
      if (dir) {
        for (const asset of ["favicon.ico", "lumina-mark.png", "data-license.html", "hdr/studio_small_09_1k.hdr"])
          cpSync("public/" + asset, dir + "/" + asset)
      }
    },
  }, {
    name: "lumina-state-reload",
    handleHotUpdate({ file, server }) {
      // Stores and service queues must share one module generation. Fast
      // Refresh can otherwise leave mounted consumers using the old singleton.
      if (/\/src\/(?:.*\.ts|i18n\/context\.tsx)$/.test(file)
        && !/(?:\/__tests__\/|\.test\.)/.test(file)) {
        server.ws.send({ type: "full-reload" });
        return [];
      }
    },
  }, react()],
  // Pre-bundle every external npm dependency the app uses, eagerly. Vite's
  // dep optimizer normally auto-scans entry files for imports, but the
  // discovery order and even the discovered set can vary between starts
  // (especially after the dev-server is restarted while a browser tab is
  // still open with the previous hash). When that happens the browser
  // requests files like ``@dnd-kit_core.js?v=<old hash>`` which no longer
  // exist in the freshly-pre-bundled deps directory — Vite returns 504 or
  // its SPA HTML fallback, the page goes blank.
  //
  // Listing every dep explicitly forces a stable, complete pre-bundle on
  // every cold start: every entry below appears in ``deps/_metadata.json``
  // regardless of scan order, so a refresh after a restart finds the file
  // it expects. This list mirrors what the auto-scanner currently
  // discovers; keep it in sync when adding a new top-level npm dep
  // (everything ``import``ed from a non-relative path that isn't
  // ``./*``/``../*``).
  //
  // 把应用使用的每个外部 npm 依赖都显式登记，强制每次冷启动都稳定地全量预打包。
  // Vite 默认的依赖扫描器在不同启动之间可能产生不同的依赖顺序甚至漏扫，导致
  // 旧浏览器标签按旧 hash 请求的文件在新 deps 目录里不存在，触发 504 / SPA
  // HTML 兜底 → 白屏。把每条 dep 列出可彻底消除这一不确定性。
  optimizeDeps: {
    include: [
      "@lumina/workshop-sdk",
      "@dnd-kit/core",
      "@floating-ui/react",
      "@react-three/drei",
      "@react-three/fiber",
      "axios",
      "framer-motion",
      "qrcode",
      "react",
      "react-cropper",
      "react-dom",
      "react-dom/client",
      "react/jsx-dev-runtime",
      "react/jsx-runtime",
      "read-excel-file/browser",
      "three",
      "zustand",
      "zustand/middleware",
      "zustand/react/shallow",
    ],
  },
  // Keep Vite's pre-bundle cache in one stable project-local directory.
  // Combined with the explicit optimizeDeps list above, this makes local
  // restarts deterministic and prevents stale module hashes from blanking
  // the live tab.
  // 将 Vite 预打包缓存固定在项目本地目录；配合上方显式 optimizeDeps 列表，
  // 使本地重启稳定，避免旧模块 hash 触发白屏。
  cacheDir: "node_modules/.vite",
  server: {
    ...resolveDevServerConfig(process.env),
    watch: { ignored: ["**/__tests__/**", "**/*.test.*", "**/.scratch/**"] },
    proxy: {
      "/api": {
        target: resolveApiProxyTarget(process.env),
        changeOrigin: true,
        configure(proxy) {
          proxy.on("error", (_error, request, downstream) => {
            if (!isFileDownload(request) || downstream.headersSent || downstream.destroyed || downstream.writableEnded) {
              return;
            }
            // Closing an unanswered socket can make Chrome silently resend a GET.
            // A marked response lets the download client own its single retry.
            downstream.writeHead(502, {
              [FILE_PROXY_TRANSPORT_ERROR_HEADER]: "1",
              "Cache-Control": "no-store",
            }).end();
          });
          proxy.on("proxyRes", (upstream, request, downstream) => {
            if (!isFileDownload(request)) return;
            // Reserve this header for the proxy's own connection failures.
            delete upstream.headers[FILE_PROXY_TRANSPORT_ERROR_HEADER];
            // A partial upstream body never emits "end". Close the browser
            // socket as well so fetch can discard the partial file and retry.
            upstream.once("close", () => {
              if (!upstream.complete) downstream.destroy();
            });
          });
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/setupTests.ts",
    // Memory cap: bound fork pool to avoid runaway memory when multiple
    // vitest invocations stack up (especially from concurrent agent calls).
    // Default would be `maxForks = CPU count` (~10 workers * ~1GB each).
    // Override via env LUMINA_VITEST_MAX_FORKS if a release sweep needs more.
    pool: "forks",
    maxWorkers: Number(process.env.LUMINA_VITEST_MAX_FORKS ?? 2),
  },
})
