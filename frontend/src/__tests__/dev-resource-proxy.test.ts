// @vitest-environment node
import { once } from "node:events";
import { createServer, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { createServer as createViteServer, type ViteDevServer } from "vite";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { FILE_PROXY_TRANSPORT_ERROR_HEADER } from "../../devServerConfig";
import viteConfig from "../../vite.config";
import { downloadResourceBlob } from "../api/client";

const filePath = "/api/files/model?revision=1";
const contents = Buffer.from([0, 255, 13, 10, 42, 0, 128, 1]);
let api: Server;
let vite: ViteDevServer;
let origin: string;

beforeEach(async () => {
  api = createServer();
  api.listen(0, "127.0.0.1");
  await once(api, "listening");
  const target = `http://127.0.0.1:${(api.address() as AddressInfo).port}`;
  const proxy = viteConfig.server!.proxy!["/api"];
  if (typeof proxy === "string") throw new Error("Expected API proxy options");
  vite = await createViteServer({
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    optimizeDeps: { noDiscovery: true },
    server: { hmr: false, watch: null, proxy: { "/api": { ...proxy, target } } },
  });
  const server = vite.httpServer!;
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

afterEach(async () => {
  vi.restoreAllMocks();
  await vite?.close();
  api.closeAllConnections();
  await new Promise<void>((resolve) => api.close(() => resolve()));
});

it.each(["before headers", "during the body"])("downloads every byte after an upstream reset %s", async (phase) => {
  const requests: string[] = [];
  let partial: ServerResponse | undefined;
  api.on("request", (request, response) => {
    requests.push(`${request.method} ${request.url}`);
    if (requests.length > 1) {
      response.end(contents);
    } else if (phase === "before headers") {
      request.socket.destroy();
    } else {
      partial = response;
      response.writeHead(200, { "Content-Length": contents.length });
      response.write(contents.subarray(0, 2));
    }
  });
  const fetch = globalThis.fetch;
  const replies: Response[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (...args) => {
    const response = await fetch(...args);
    replies.push(response);
    // For a partial file, cut the upstream only once the real fetch has received headers.
    partial?.destroy();
    partial = undefined;
    return response;
  });
  const blob = await downloadResourceBlob(origin + filePath, { signal: AbortSignal.timeout(10000) });
  expect(Buffer.from(await blob.arrayBuffer())).toEqual(contents);
  expect(requests).toEqual([`GET ${filePath}`, `GET ${filePath}`]);
  if (phase === "before headers") expect(replies[0].headers.get("cache-control")).toBe("no-store");
}, 15000);

it("reports a second upstream reset as a transport failure after two GETs", async () => {
  let requests = 0;
  api.on("request", (request) => {
    requests++;
    request.socket.destroy();
  });
  await expect(downloadResourceBlob(origin + filePath)).rejects.toMatchObject({ response: { status: null } });
  expect(requests).toBe(2);
});

it("tries a refused upstream connection twice and reports a transport failure", async () => {
  await new Promise<void>((resolve) => api.close(() => resolve()));
  const requests: string[] = [];
  vite.httpServer!.on("request", (request) => requests.push(`${request.method} ${request.url}`));
  await expect(downloadResourceBlob(origin + filePath)).rejects.toMatchObject({ response: { status: null } });
  expect(requests).toEqual([`GET ${filePath}`, `GET ${filePath}`]);
});

it.each([500, 502])("preserves an empty upstream HTTP %i without retrying it", async (status) => {
  let requests = 0;
  api.on("request", (_request, response) => {
    requests++;
    // Only the local proxy can mark a 502 as its own transport error.
    if (status === 502) response.setHeader(FILE_PROXY_TRANSPORT_ERROR_HEADER, "1");
    response.writeHead(status, { "Content-Type": "text/plain" }).end();
  });
  await expect(downloadResourceBlob(origin + filePath)).rejects.toMatchObject({ response: { status } });
  expect(requests).toBe(1);
});

it.each([["POST", filePath], ["GET", "/api/files-metadata"]])(
  "preserves HTTP errors for %s %s",
  async (method, path) => {
    let requests = 0;
    api.on("request", (request, response) => {
      requests++;
      if (requests === 1) request.socket.destroy();
      else response.writeHead(502, { [FILE_PROXY_TRANSPORT_ERROR_HEADER]: "1" }).end("upstream error");
    });
    await expect(downloadResourceBlob(origin + path, { method })).rejects.toMatchObject({ response: { status: 500 } });
    expect(requests).toBe(1);
    await expect(downloadResourceBlob(origin + path, { method })).rejects.toMatchObject({
      response: { status: 502, data: "upstream error" },
    });
    expect(requests).toBe(2);
  },
);
