"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");

const {
  createNativeSerialBridge,
  normalizeEndpointKey,
  SERIAL_EVENT_CHANNEL,
} = require("../native-serial-bridge.cjs");
const { installSerialWorker } = require("../serial-worker.cjs");

class FakeChildProcess extends EventEmitter {
  constructor(handler) {
    super();
    this.handler = handler;
    this.killed = false;
    this.messages = [];
  }

  postMessage(msg) {
    this.messages.push(msg);
    if (this.handler) {
      this.handler(msg, this);
    }
  }

  kill() {
    if (this.killed) return;
    this.killed = true;
    queueMicrotask(() => this.emit("exit", 0));
  }
}

class FakeWebContents extends EventEmitter {
  constructor(id = 1, url = "http://127.0.0.1:4174/") {
    super();
    this.id = id;
    this._url = url;
    this.sent = [];
    this.destroyed = false;
  }

  isDestroyed() {
    return this.destroyed;
  }

  send(channel, payload) {
    this.sent.push({ channel, payload });
  }
}

function makeEvent(webContents, url = "http://127.0.0.1:4174/") {
  const frame = { url };
  return { sender: webContents, senderFrame: frame };
}

test("normalizeEndpointKey deduplicates macOS tty/cu aliases and Windows COM prefixes", () => {
  assert.equal(
    normalizeEndpointKey("/dev/tty.usbmodem14101", "darwin"),
    normalizeEndpointKey("/dev/cu.usbmodem14101", "darwin"),
  );
  assert.equal(
    normalizeEndpointKey("\\\\.\\COM12", "win32"),
    normalizeEndpointKey("com12", "win32"),
  );
});

test("gracefully degrades when native serialport binding is missing", async () => {
  const wc = new FakeWebContents(1);
  const event = makeEvent(wc);
  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: () => true,
    pickPort: async () => null,
    spawnWorker: () => {
      const child = new FakeChildProcess();
      queueMicrotask(() => child.emit("message", { type: "unavailable", error: "serial_binding_missing" }));
      return child;
    },
  });

  const status = await bridge.getStatus(event);
  assert.equal(status.status, "unavailable");
  assert.equal(status.error, "serial_binding_missing");
  assert.equal(bridge.isNativePathActive(), false);

  const req = await bridge.requestLease(event, { ownerInstanceId: "probe:1" });
  assert.equal(req.status, "error");
  assert.equal(req.error, "serial_binding_missing");
  await bridge.dispose();
});

test("enforces exclusive endpoint lease, rejects untrusted senders, and supports atomic fast-handoff without reopen", async () => {
  const wc = new FakeWebContents(10);
  const event = makeEvent(wc);
  let openCount = 0;
  let closeCount = 0;
  const writtenChunks = [];
  let activePortChild = null;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => ev.sender === wc,
    pickPort: async (_ev, ports) => ports[0].path,
    platform: "darwin",
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [
              { path: "/dev/cu.usbmodem101", manufacturer: "NeutralLab", vendorId: "1234", productId: "5678" },
            ],
          }));
        } else if (msg.command === "open") {
          openCount += 1;
          activePortChild = c;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "write") {
          writtenChunks.push(Buffer.from(msg.bytes).toString("utf8"));
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "write", ok: true }));
        } else if (msg.command === "close") {
          closeCount += 1;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  // Untrusted sender rejected
  const badEvent = makeEvent(new FakeWebContents(99));
  const denied = await bridge.requestLease(badEvent, { ownerInstanceId: "probe:1" });
  assert.equal(denied.status, "error");
  assert.equal(denied.error, "untrusted_sender");

  // Acquire lease for probe
  const leased = await bridge.requestLease(event, { ownerInstanceId: "probe:session-1" });
  assert.equal(leased.status, "leased");
  assert.ok(leased.leaseHandle.length >= 24);

  // Second request on same endpoint before open must NOT overwrite selected-but-unopened lease
  const busyAttempt = await bridge.requestLease(event, { ownerInstanceId: "plugin:other" });
  assert.equal(busyAttempt.status, "busy");
  assert.equal(busyAttempt.error, "serial_port_busy");
  assert.equal(busyAttempt.ownerInstanceId, "probe:session-1");

  // Open once
  const opened = await bridge.openLease(event, leased.leaseHandle, { baudRate: 115200 });
  assert.equal(opened.status, "ok");
  assert.equal(openCount, 1);

  // Atomic fast-handoff to confirmed enabled plugin without closing/reopening
  const trailing = new TextEncoder().encode("{\"extra\":1}\n");
  const handed = await bridge.handoffLease(event, leased.leaseHandle, {
    nextOwnerInstanceId: "plugin:example.reader@1.0.0#g1",
    trailingBytes: trailing,
  });
  assert.equal(handed.status, "ok");
  assert.notEqual(handed.leaseHandle, leased.leaseHandle);
  assert.equal(openCount, 1);
  assert.equal(closeCount, 0);

  // Old probe handle is immediately invalid
  const staleWrite = await bridge.writeLease(event, leased.leaseHandle, new Uint8Array([65]));
  assert.equal(staleWrite.status, "error");
  assert.equal(staleWrite.error, "invalid_lease");

  // New owner can write on the exact same open worker
  const okWrite = await bridge.writeLease(event, handed.leaseHandle, new TextEncoder().encode("PING\n"));
  assert.equal(okWrite.status, "ok");
  assert.deepEqual(writtenChunks, ["PING\n"]);

  // Trailing bytes were forwarded to the new owner handle
  const trailingEvent = wc.sent.find(
    (item) => item.channel === SERIAL_EVENT_CHANNEL && item.payload.leaseHandle === handed.leaseHandle && item.payload.type === "data",
  );
  assert.ok(trailingEvent);
  assert.equal(Buffer.from(trailingEvent.payload.data).toString("utf8"), "{\"extra\":1}\n");

  // Incoming worker data routes to new owner handle
  activePortChild.emit("message", { type: "data", data: new TextEncoder().encode("PONG\n") });
  const pongEvent = wc.sent.find(
    (item) => item.payload.type === "data" && Buffer.from(item.payload.data).toString("utf8") === "PONG\n",
  );
  assert.ok(pongEvent);
  assert.equal(pongEvent.payload.ownerInstanceId, "plugin:example.reader@1.0.0#g1");

  // Close releases lease cleanly
  const closed = await bridge.closeLease(event, handed.leaseHandle);
  assert.equal(closed.status, "ok");
  assert.equal(closeCount, 1);
  await bridge.dispose();
});

test("closes late open completion after timeout and reclaims leases on crash or navigation", async () => {
  const wc = new FakeWebContents(20);
  const event = makeEvent(wc);
  let openChild = null;
  let openRequestId = null;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: () => true,
    pickPort: async (_ev, ports) => ports[0].path,
    operationMs: 40,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/ttyUSB0", manufacturer: "Generic" }],
          }));
        } else if (msg.command === "open") {
          // Stall open past operationMs to simulate late open completion.
          openChild = c;
          openRequestId = msg.requestId;
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  const leased = await bridge.requestLease(event, { ownerInstanceId: "probe:slow" });
  assert.equal(leased.status, "leased");

  const openRes = await bridge.openLease(event, leased.leaseHandle);
  assert.equal(openRes.status, "error");
  assert.equal(openRes.error, "serial_operation_timeout");

  // Worker must have been sent a best-effort close and killed.
  assert.ok(openChild.messages.some((m) => m.command === "close"));
  assert.equal(openChild.killed, true);
  assert.ok(openRequestId !== null);

  // Navigation reclaims any newly leased ports for that webContents
  const leased2 = await bridge.requestLease(event, { ownerInstanceId: "plugin:nav-test" });
  assert.equal(leased2.status, "leased");
  wc.emit("did-navigate");
  await new Promise((r) => setTimeout(r, 15));
  const afterNav = await bridge.writeLease(event, leased2.leaseHandle, new Uint8Array([1]));
  assert.equal(afterNav.status, "error");
  assert.equal(afterNav.error, "invalid_lease");

  await bridge.dispose();
});

test("releaseOwner reclaims leases on plugin hot-reload or disable", async () => {
  const wc = new FakeWebContents(30);
  const event = makeEvent(wc);
  let closeCalled = 0;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: () => true,
    pickPort: async (_ev, ports) => ports[0].path,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/ttyACM0", manufacturer: "Lab" }],
          }));
        } else if (msg.command === "open") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "close") {
          closeCalled += 1;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  const leased = await bridge.requestLease(event, { ownerInstanceId: "plugin:hot@1.0.0" });
  assert.equal(leased.status, "leased");
  assert.equal((await bridge.openLease(event, leased.leaseHandle)).status, "ok");

  const rel = await bridge.releaseOwner(event, "plugin:hot@1.0.0");
  assert.equal(rel.status, "ok");
  assert.equal(rel.releasedCount, 1);
  assert.equal(closeCalled, 1);
  await bridge.dispose();
});

test("installSerialWorker opens 115200 8N1 without flow control and sanitizes port metadata", async () => {
  const parentPort = new EventEmitter();
  const replies = [];
  parentPort.postMessage = (msg) => replies.push(msg);

  let openedOptions = null;
  class MockSerialPort extends EventEmitter {
    static async list() {
      return [
        { path: "/dev/cu.test1", manufacturer: "Bad\u0007Name\n", friendlyName: "Meter\t1", vendorId: "1234", productId: "abcd" },
      ];
    }
    constructor(opts) {
      super();
      openedOptions = opts;
      this.isOpen = false;
    }
    open(cb) {
      this.isOpen = true;
      cb(null);
    }
    write(_buf, cb) {
      cb(null);
    }
    drain(cb) {
      cb(null);
    }
    close(cb) {
      this.isOpen = false;
      cb(null);
    }
  }

  installSerialWorker(parentPort, MockSerialPort);
  parentPort.emit("message", { data: { requestId: 1, command: "list" } });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(replies[0].ok, true);
  assert.equal(replies[0].value[0].manufacturer, "Bad Name");
  assert.equal(replies[0].value[0].friendlyName, "Meter 1");

  parentPort.emit("message", { data: { requestId: 2, command: "open", path: "/dev/cu.test1" } });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(replies[1].ok, true);
  assert.equal(openedOptions.baudRate, 115200);
  assert.equal(openedOptions.dataBits, 8);
  assert.equal(openedOptions.stopBits, 1);
  assert.equal(openedOptions.parity, "none");
  assert.equal(openedOptions.rtscts, false);
  assert.equal(openedOptions.lock, true);
});
