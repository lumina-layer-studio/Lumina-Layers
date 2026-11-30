// @vitest-environment node
import { once } from "node:events";
import { createServer, get, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { createServer as createViteServer } from "vite";
import { expect, it } from "vitest";
import viteConfig from "../../vite.config";

it("closes the downstream file stream when the API drops a partial response", async () => {
  let upstream: ServerResponse | undefined;
  const api = createServer((_req, res) => {
    upstream = res;
    res.writeHead(200, { "Content-Length": "8" });
    res.write("part");
  });
  api.listen(0, "127.0.0.1");
  await once(api, "listening");
  const target = `http://127.0.0.1:${(api.address() as AddressInfo).port}`;
  const proxy = viteConfig.server!.proxy!["/api"];
  if (typeof proxy === "string") throw new Error("Expected API proxy options");
  const vite = await createViteServer({
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    optimizeDeps: { noDiscovery: true },
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null, proxy: { "/api": { ...proxy, target } } },
  });
  try {
    await vite.listen();
    const port = (vite.httpServer!.address() as AddressInfo).port;
    const result = await new Promise<string>((resolve, reject) => {
      const request = get(`http://127.0.0.1:${port}/api/files/test`, (response) => {
        response.once("data", () => upstream!.destroy());
        response.on("error", reject);
        response.once("aborted", () => resolve("interrupted"));
        response.once("end", () => resolve("complete"));
      });
      request.on("error", reject);
      request.setTimeout(2000, () => request.destroy(new Error("Proxy left a truncated file open")));
    });
    expect(result).toBe("interrupted");
  } finally {
    await vite.close();
    api.closeAllConnections();
    api.close();
  }
});
