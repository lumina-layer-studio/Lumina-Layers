"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");
const helper = require(path.join(__dirname, "../backend-endpoint.cjs"));

const health = id => JSON.stringify({ status: "ok", service: "lumina-studio", desktop_instance_id: id });

test("a real socket reset before or during a response leaves the next probe usable", async t => {
  let attempts = 0;
  const server = http.createServer((req, res) => {
    attempts++;
    if (attempts === 1) {
      req.socket.destroy();
      return;
    }
    const body = health("owned");
    res.writeHead(200, { "content-type": "application/json", "content-length": Buffer.byteLength(body) });
    if (attempts === 2) {
      res.write(body.slice(0, 12), () => res.destroy());
      return;
    }
    res.end(body);
  });
  await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); }));
  const url = `http://127.0.0.1:${server.address().port}/api/health`;
  for (const expected of [false, false, true]) {
    assert.equal(await helper.probeHealthOnce({ url, instanceId: "owned" }).promise, expected);
  }
  assert.equal(attempts, 3);
});

test("one probe accepts the owned backend and rejects a foreign instance", async t => {
  const owned = http.createServer((_req, res) => {
    res.setHeader("content-type", "application/json");
    res.end(health("owned"));
  });
  await new Promise((resolve, reject) => owned.once("error", reject).listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => { owned.closeAllConnections(); owned.close(resolve); }));
  const url = `http://127.0.0.1:${owned.address().port}/api/health`;
  const { promise: accepted } = helper.probeHealthOnce({ url, instanceId: "owned" });
  assert.equal(await accepted, true);
  const { promise: rejected } = helper.probeHealthOnce({ url, instanceId: "someone-else" });
  assert.equal(await rejected, false);
});

test("a keep-alive foreign backend cannot pin later probes to the wrong socket", async t => {
  // Connection 1 imitates the stale foreign process: it answers a health
  // document for a null desktop instance with Connection: keep-alive and
  // keeps the socket open, exactly like a pooled HTTP agent would prefer.
  // Every later connection imitates the owned backend that has come up since.
  const connections = [];
  const sockets = new Set();
  const server = net.createServer(socket => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
    const entry = { id: connections.length + 1, chunks: [], closedAt: null, connectionHeader: null };
    connections.push(entry);
    socket.on("data", chunk => {
      entry.chunks.push(chunk);
      const text = Buffer.concat(entry.chunks).toString("utf8");
      if (!text.includes("\r\n\r\n")) return;
      const headers = text.split("\r\n");
      const connectionLine = headers.find(line => /^connection:/i.test(line)) || "";
      entry.connectionHeader = (connectionLine.split(":")[1] || "").trim().toLowerCase();
      const body = entry.id === 1 ? health(null) : health("owned");
      socket.write([
        "HTTP/1.1 200 OK",
        "Content-Type: application/json",
        `Content-Length: ${Buffer.byteLength(body)}`,
        entry.id === 1 ? "Connection: keep-alive" : "Connection: close",
        "", body,
      ].join("\r\n"));
      if (entry.id !== 1) socket.end();
    });
    socket.on("close", () => { entry.closedAt = Date.now(); });
  });
  await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => { for (const socket of sockets) socket.destroy(); server.close(resolve); }));
  const url = `http://127.0.0.1:${server.address().port}/api/health`;

  const first = helper.probeHealthOnce({ url, instanceId: "owned" });
  assert.equal(await first.promise, false, "the foreign null instance must not satisfy the probe");
  const deadline = Date.now() + 1000;
  while (connections[0] && connections[0].closedAt === null && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  assert.ok(connections[0].closedAt !== null, "the refused keep-alive connection must be destroyed, not pooled");

  const second = helper.probeHealthOnce({ url, instanceId: "owned" });
  assert.equal(await second.promise, true, "the owned backend answers once the foreign connection is gone");
  assert.ok(connections.length >= 2, "the healthy probe must open a fresh connection instead of reusing connection 1");
  assert.equal(connections[0].connectionHeader, "close", "probes must request Connection: close");
  assert.equal(connections[1].connectionHeader, "close", "probes must request Connection: close");
});

test("probe destroy() aborts the in-flight request without leaking sockets", async t => {
  const connections = [];
  const sockets = new Set();
  const server = net.createServer(socket => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
    const entry = { closedAt: null };
    connections.push(entry);
    socket.on("data", () => {});
    socket.on("close", () => { entry.closedAt = Date.now(); });
  });
  await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise(resolve => { for (const socket of sockets) socket.destroy(); server.close(resolve); }));
  const probe = helper.probeHealthOnce({ url: `http://127.0.0.1:${server.address().port}/api/health`, instanceId: "owned" });
  // The peer never answers; canceling locally must close the socket.
  await new Promise(resolve => setTimeout(resolve, 50));
  probe.destroy();
  const deadline = Date.now() + 1000;
  while (connections[0] && connections[0].closedAt === null && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  assert.ok(connections[0].closedAt !== null, "destroy() must close the probe socket");
  assert.equal(await probe.promise, false, "destroy() must settle the probe promise to false");
});

test("probe supports two-argument HTTP stubs, request timeouts, destroy-less responses, and silent-stub cancellation", async () => {
  const { EventEmitter } = require("node:events");
  const requests = [];
  const mockHttp = {
    get(...args) {
      assert.equal(args.length, 2, "probe must call http.get(options, callback) with two arguments");
      const [options, callback] = args;
      assert.equal(options.agent, false);
      assert.equal(options.headers?.Connection, "close");
      assert.equal(options.hostname, "127.0.0.1");
      assert.equal(String(options.port), "8001");
      assert.equal(options.path, "/api/health?check=1");
      const request = new EventEmitter();
      request.respond = callback;
      request.setTimeout = (_delay, handler) => { request.timeout = handler; };
      request.destroy = () => { request.destroyed = true; };
      requests.push(request);
      return request;
    },
  };

  const rejected = helper.probeHealthOnce({
    url: "http://127.0.0.1:8001/api/health?check=1",
    instanceId: "owned",
    http: mockHttp,
  });
  requests[0].respond({ statusCode: 503, resume() {} });
  assert.equal(await rejected.promise, false);
  assert.equal(requests[0].destroyed, true, "rejecting a destroy-less response still destroys the request");

  const timedOut = helper.probeHealthOnce({
    url: "http://127.0.0.1:8001/api/health?check=1",
    instanceId: "owned",
    http: mockHttp,
  });
  requests[1].timeout();
  assert.equal(await timedOut.promise, false, "request.setTimeout handler resolves the probe to false");
  assert.equal(requests[1].destroyed, true);

  const canceled = helper.probeHealthOnce({
    url: "http://127.0.0.1:8001/api/health?check=1",
    instanceId: "owned",
    http: mockHttp,
  });
  // This request stub never emits "error" on destroy(); promise must still settle immediately.
  canceled.destroy();
  canceled.destroy();
  assert.equal(requests[2].destroyed, true);
  assert.equal(await canceled.promise, false);
});
