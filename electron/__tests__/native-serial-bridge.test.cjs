"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");

const {
  createNativeSerialBridge,
  evaluateInstalledSerialPluginOwner,
  createHostSerialOwnerAuthorizer,
  createNativeSerialPortPicker,
  normalizeEndpointKey,
  leaseEventChannel,
} = require("../native-serial-bridge.cjs");
const { isTrustedMainFrameSender } = require("../generated-file-directory.cjs");
const { installSerialWorker } = require("../serial-worker.cjs");

const TRUSTED_URL = "http://127.0.0.1:4174/";

class FakeChildProcess extends EventEmitter {
  constructor(handler, { autoEmitExit = true } = {}) {
    super();
    this.handler = handler;
    this.autoEmitExit = autoEmitExit;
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
    if (this.autoEmitExit) {
      queueMicrotask(() => this.emit("exit", 0));
    }
  }
}

class FakeWebContents extends EventEmitter {
  constructor(id = 1, url = TRUSTED_URL) {
    super();
    this.id = id;
    this.mainFrame = { url };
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

function makeTrustedWindowAndEvent(id = 1, url = TRUSTED_URL) {
  const wc = new FakeWebContents(id, url);
  const win = { webContents: wc };
  const event = { sender: wc, senderFrame: wc.mainFrame };
  return { wc, win, event };
}

test("real isTrustedMainFrameSender accepts exact mainFrame + URL and rejects subframes or wrong URLs", () => {
  const { wc, win, event } = makeTrustedWindowAndEvent(1, TRUSTED_URL);
  assert.equal(isTrustedMainFrameSender(event, win, TRUSTED_URL), true);

  // Subframe of same webContents MUST be rejected
  const subframeEvent = { sender: wc, senderFrame: { url: TRUSTED_URL } };
  assert.equal(isTrustedMainFrameSender(subframeEvent, win, TRUSTED_URL), false);

  // Wrong URL on mainFrame MUST be rejected
  const badUrlWc = new FakeWebContents(2, "http://127.0.0.1:4174/evil");
  assert.equal(
    isTrustedMainFrameSender(
      { sender: badUrlWc, senderFrame: badUrlWc.mainFrame },
      { webContents: badUrlWc },
      TRUSTED_URL,
    ),
    false,
  );
});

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

test("getStatus checks binding availability without triggering port list() and degrades cleanly when missing", async () => {
  const { win, event } = makeTrustedWindowAndEvent(1);
  let listCount = 0;

  const readyBridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    pickPort: async () => null,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          listCount += 1;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "list", ok: true, value: [] }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  const okStatus = await readyBridge.getStatus(event);
  assert.equal(okStatus.status, "ready");
  assert.equal(listCount, 0, "getStatus must NOT trigger port enumeration list()");
  await readyBridge.dispose();

  const missingBridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
    pickPort: async () => null,
    spawnWorker: () => {
      const child = new FakeChildProcess();
      queueMicrotask(() => child.emit("message", { type: "unavailable", error: "serial_binding_missing" }));
      return child;
    },
  });

  const status = await missingBridge.getStatus(event);
  assert.equal(status.status, "unavailable");
  assert.equal(status.error, "serial_binding_missing");
  assert.equal(missingBridge.isNativePathActive(), false);

  const req = await missingBridge.requestLease(event, { ownerInstanceId: "probe:1" });
  assert.equal(req.status, "error");
  assert.equal(req.error, "serial_binding_missing");
  await missingBridge.dispose();
});

test("enforces real mainFrame IPC check, scoped lease channels, owner auth, and buffered zero-loss handoff", async () => {
  const { wc, win, event } = makeTrustedWindowAndEvent(10);
  let openCount = 0;
  let closeCount = 0;
  const writtenChunks = [];
  let activePortChild = null;
  const allowedOwners = new Set(["probe:session-1", "plugin:example.reader@1.0.0#g1"]);

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: ({ ownerInstanceId }) => allowedOwners.has(ownerInstanceId),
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

  // Subframe & foreign window rejected by real isTrustedMainFrameSender
  const subframeEvent = { sender: wc, senderFrame: { url: TRUSTED_URL } };
  assert.equal((await bridge.getStatus(subframeEvent)).error, "untrusted_sender");
  const foreign = makeTrustedWindowAndEvent(99);
  assert.equal((await bridge.requestLease(foreign.event, { ownerInstanceId: "probe:session-1" })).error, "untrusted_sender");

  // Unauthorized self-reported owner rejected
  const unauth = await bridge.requestLease(event, { ownerInstanceId: "plugin:spoofed" });
  assert.equal(unauth.status, "error");
  assert.equal(unauth.error, "serial_owner_unauthorized");

  // Acquire lease for probe
  const leased = await bridge.requestLease(event, { ownerInstanceId: "probe:session-1" });
  assert.equal(leased.status, "leased");
  assert.ok(leased.leaseHandle.length >= 24);

  // Second request on same endpoint before open returns busy
  const busyAttempt = await bridge.requestLease(event, { ownerInstanceId: "plugin:example.reader@1.0.0#g1" });
  assert.equal(busyAttempt.status, "busy");
  assert.equal(busyAttempt.error, "serial_port_busy");

  // Open once
  const opened = await bridge.openLease(event, leased.leaseHandle, { baudRate: 115200 });
  assert.equal(opened.status, "ok");
  assert.equal(openCount, 1);

  // Unauthorized handoff target rejected AND immediately releases the host probe lease
  const badHandoff = await bridge.handoffLease(event, leased.leaseHandle, {
    nextOwnerInstanceId: "plugin:unconfirmed",
  });
  assert.equal(badHandoff.status, "error");
  assert.equal(badHandoff.error, "serial_owner_unauthorized");
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);
  assert.equal(closeCount, 1);

  // Re-acquire and open a fresh probe lease for the valid fast-handoff check
  const leased2 = await bridge.requestLease(event, { ownerInstanceId: "probe:session-1" });
  assert.equal(leased2.status, "leased");
  const opened2 = await bridge.openLease(event, leased2.leaseHandle, { baudRate: 115200 });
  assert.equal(opened2.status, "ok");
  assert.equal(openCount, 2);

  // Atomic fast-handoff buffers trailingBytes + bytes arriving BEFORE resumeLease
  const trailing = new TextEncoder().encode("abc");
  const handed = await bridge.handoffLease(event, leased2.leaseHandle, {
    nextOwnerInstanceId: "plugin:example.reader@1.0.0#g1",
    trailingBytes: trailing,
  });
  assert.equal(handed.status, "ok");
  assert.notEqual(handed.leaseHandle, leased2.leaseHandle);
  assert.equal(openCount, 2);
  assert.equal(closeCount, 1);

  // Nothing emitted yet before new owner subscribes and calls resumeLease
  const scopedChannel = leaseEventChannel(handed.leaseHandle);
  assert.equal(wc.sent.filter((item) => item.channel === scopedChannel).length, 0);

  // Incoming worker bytes during handoff window are buffered in order
  activePortChild.emit("message", { type: "data", data: new TextEncoder().encode("def") });

  // New owner subscribes and calls resumeLease -> receives "abc" then "def" on scoped channel ONLY
  const resumed = await bridge.resumeLease(event, handed.leaseHandle);
  assert.equal(resumed.status, "ok");
  assert.equal(resumed.flushedCount, 2);

  const scopedData = wc.sent
    .filter((item) => item.channel === scopedChannel && item.payload.type === "data")
    .map((item) => Buffer.from(item.payload.data).toString("utf8"));
  assert.deepEqual(scopedData, ["abc", "def"]);

  // Event payload MUST NOT leak leaseHandle or ownerInstanceId
  for (const item of wc.sent) {
    assert.equal("leaseHandle" in item.payload, false);
    assert.equal("ownerInstanceId" in item.payload, false);
  }

  // Old probe handle is immediately invalid
  const staleWrite = await bridge.writeLease(event, leased2.leaseHandle, new Uint8Array([65]));
  assert.equal(staleWrite.status, "error");
  assert.equal(staleWrite.error, "invalid_lease");

  // New owner can write on the exact same open worker
  const okWrite = await bridge.writeLease(event, handed.leaseHandle, new TextEncoder().encode("PING\n"));
  assert.equal(okWrite.status, "ok");
  assert.deepEqual(writtenChunks, ["PING\n"]);

  const closed = await bridge.closeLease(event, handed.leaseHandle);
  assert.equal(closed.status, "ok");
  assert.equal(closeCount, 2);
  await bridge.dispose();
});

test("holds endpoint lock until worker close ack and process exit complete", async () => {
  const { win, event } = makeTrustedWindowAndEvent(15);
  let resolveDelayedClose = null;
  let openWorkerChild = null;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
    pickPort: async (_ev, ports) => ports[0].path,
    platform: "win32",
    operationMs: 500,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "COM1", manufacturer: "Lab", vendorId: "1111", productId: "2222" }],
          }));
        } else if (msg.command === "open") {
          openWorkerChild = c;
          c.autoEmitExit = false;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "close") {
          resolveDelayedClose = () => {
            c.emit("message", { requestId: msg.requestId, command: "close", ok: true });
          };
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  const leased = await bridge.requestLease(event, { ownerInstanceId: "plugin:a" });
  assert.equal(leased.status, "leased");
  assert.equal((await bridge.openLease(event, leased.leaseHandle)).status, "ok");

  // Start closing (close ack has NOT returned yet)
  const closePromise = bridge.closeLease(event, leased.leaseHandle);
  await new Promise((r) => setTimeout(r, 15));

  // Second request on COM1 while close is still pending MUST return busy
  const duringClose = await bridge.requestLease(event, { ownerInstanceId: "plugin:b" });
  assert.equal(duringClose.status, "busy");
  assert.equal(duringClose.error, "serial_port_busy");

  // Now worker acknowledges close, but child process has NOT emitted `exit` yet
  resolveDelayedClose();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(openWorkerChild.killed, true);

  const beforeExit = await bridge.requestLease(event, { ownerInstanceId: "plugin:b" });
  assert.equal(beforeExit.status, "busy");

  // Emit `exit` -> closePromise resolves and endpoint lock is finally released
  openWorkerChild.emit("exit", 0);
  assert.equal((await closePromise).status, "ok");

  const afterExit = await bridge.requestLease(event, { ownerInstanceId: "plugin:b" });
  assert.equal(afterExit.status, "leased");
  await bridge.dispose();
});

test("selected-not-open lease expires after short TTL and rejects changed endpoint fingerprint", async () => {
  const { win, event } = makeTrustedWindowAndEvent(16);
  let currentProductId = "1111";

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
    pickPort: async (_ev, ports) => ports[0].path,
    selectionTtlMs: 35,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/cu.meter", manufacturer: "Lab", vendorId: "aaaa", productId: currentProductId }],
          }));
        } else if (msg.command === "open") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "close") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  // 1. TTL expiration
  const leased1 = await bridge.requestLease(event, { ownerInstanceId: "probe:ttl" });
  assert.equal(leased1.status, "leased");
  await new Promise((r) => setTimeout(r, 55));
  const openExpired = await bridge.openLease(event, leased1.leaseHandle);
  assert.equal(openExpired.status, "error");
  assert.ok(openExpired.error === "invalid_lease" || openExpired.error === "lease_selection_expired");

  // 2. Device swapped on same path before open -> rejected
  const leased2 = await bridge.requestLease(event, { ownerInstanceId: "probe:swap" });
  assert.equal(leased2.status, "leased");
  currentProductId = "9999";
  const openSwapped = await bridge.openLease(event, leased2.leaseHandle);
  assert.equal(openSwapped.status, "error");
  assert.equal(openSwapped.error, "serial_endpoint_changed");

  await bridge.dispose();
});

test("closes late open completion after timeout and reclaims leases on crash or navigation", async () => {
  const { wc, win, event } = makeTrustedWindowAndEvent(20);
  let openChild = null;
  let openRequestId = null;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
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

  assert.ok(openChild.messages.some((m) => m.command === "close"));
  assert.equal(openChild.killed, true);
  assert.ok(openRequestId !== null);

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
  const { win, event } = makeTrustedWindowAndEvent(30);
  let closeCalled = 0;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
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
  assert.equal(openedOptions.hupcl, false);
  assert.equal(openedOptions.lock, true);
});

test("R3 P1-02: fails closed without authorizeOwner and enforces host serial owner registry", async () => {
  const { win, event } = makeTrustedWindowAndEvent(41);
  const spawnWorker = () => {
    const child = new FakeChildProcess((msg, c) => {
      if (msg.command === "list") {
        queueMicrotask(() => c.emit("message", {
          requestId: msg.requestId,
          command: "list",
          ok: true,
          value: [{ path: "COM1", manufacturer: "Lab" }],
        }));
      } else if (msg.command === "open") {
        queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
      } else if (msg.command === "close") {
        queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
      }
    });
    queueMicrotask(() => child.emit("message", { type: "ready" }));
    return child;
  };

  // 1. No authorizeOwner -> strictly fail-closed!
  const unconfigured = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    pickPort: async (_ev, ports) => ports[0].path,
    spawnWorker,
  });
  const deniedNoAuth = await unconfigured.requestLease(event, { ownerInstanceId: "unregistered:1" });
  assert.equal(deniedNoAuth.status, "error");
  assert.equal(deniedNoAuth.error, "serial_owner_authorizer_missing");

  // 2. Host authorizer: rejects unregistered owner, allows registered verified owner, rejects after revoke
  let backendValid = true;
  const authorizer = createHostSerialOwnerAuthorizer({
    probeOwnerId: "host.hardware-probe",
    verifyPluginOwner: async () => (
      backendValid
        ? { ok: true, grantedCapabilities: ["ui", "serial"] }
        : { ok: false, error: "revoked" }
    ),
  });
  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: authorizer.authorizeOwner,
    pickPort: async (_ev, ports) => ports[0].path,
    spawnWorker,
  });

  // Unregistered arbitrary owner MUST be rejected
  const deniedUnknown = await bridge.requestLease(event, { ownerInstanceId: "rogue:1" });
  assert.equal(deniedUnknown.status, "error");
  assert.equal(deniedUnknown.error, "serial_owner_unauthorized");

  // Host probe can acquire lease, but cannot hand off to unregistered plugin
  const probeLease = await bridge.requestLease(event, { ownerInstanceId: "host.hardware-probe" });
  assert.equal(probeLease.status, "leased");
  assert.equal((await bridge.openLease(event, probeLease.leaseHandle)).status, "ok");

  const deniedHandoff = await bridge.handoffLease(event, probeLease.leaseHandle, {
    nextOwnerInstanceId: "registry:lab.meter@1.0.0#g1",
  });
  assert.equal(deniedHandoff.status, "error");
  assert.equal(deniedHandoff.error, "serial_owner_unauthorized");
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);

  // Registering verified plugin with serial capability enables handoff on a fresh probe lease
  const reg = await authorizer.registerOwner({
    ownerInstanceId: "registry:lab.meter@1.0.0#g1",
    moduleId: "lab.meter",
    version: "1.0.0",
    capabilities: ["serial"],
  });
  assert.equal(reg.ok, true);

  const probeLease2 = await bridge.requestLease(event, { ownerInstanceId: "host.hardware-probe" });
  assert.equal(probeLease2.status, "leased");
  assert.equal((await bridge.openLease(event, probeLease2.leaseHandle)).status, "ok");

  const okHandoff = await bridge.handoffLease(event, probeLease2.leaseHandle, {
    nextOwnerInstanceId: "registry:lab.meter@1.0.0#g1",
  });
  assert.equal(okHandoff.status, "ok");

  // Revoking owner rejects future requests
  authorizer.revokeOwner("registry:lab.meter@1.0.0#g1");
  await bridge.releaseOwnerByHost("registry:lab.meter@1.0.0#g1", "owner_revoked");
  const deniedAfterRevoke = await bridge.requestLease(event, {
    ownerInstanceId: "registry:lab.meter@1.0.0#g1",
  });
  assert.equal(deniedAfterRevoke.status, "error");
  assert.equal(deniedAfterRevoke.error, "serial_owner_unauthorized");
  await bridge.dispose();
});

test("R4 P1-02 & P1-05: host ignores renderer-claimed serial capability & mints webContents-bound owner IDs", async () => {
  const { win, event } = makeTrustedWindowAndEvent(77);
  const { event: otherEvent } = makeTrustedWindowAndEvent(88);
  const spawnWorker = () => {
    const child = new FakeChildProcess((msg, c) => {
      if (msg.command === "list") {
        queueMicrotask(() => c.emit("message", {
          requestId: msg.requestId,
          command: "list",
          ok: true,
          value: [{ path: "COM9", manufacturer: "Lab" }],
        }));
      } else if (msg.command === "open") {
        queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
      } else if (msg.command === "close") {
        queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
      }
    });
    queueMicrotask(() => child.emit("message", { type: "ready" }));
    return child;
  };

  // Catalog/manifest truth: lab.ui-only declares ONLY ["ui"]; lab.meter declares ["ui", "serial"]
  const catalogTruth = {
    "lab.ui-only@1.0.0": ["ui"],
    "lab.meter@1.0.0": ["ui", "serial"],
  };

  const authorizer = createHostSerialOwnerAuthorizer({
    probeOwnerId: "host.hardware-probe",
    issueHostOwnerId: true,
    verifyPluginOwner: async ({ moduleId, version }) => {
      const caps = catalogTruth[`${moduleId}@${version}`];
      if (!caps) return { ok: false, error: "serial_owner_not_active" };
      return { ok: true, grantedCapabilities: caps };
    },
  });

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: authorizer.authorizeOwner,
    pickPort: async (_ev, ports) => ports[0].path,
    spawnWorker,
  });

  // 1. UI-only plugin forging capabilities: ["serial"] & arbitrary ownerInstanceId MUST be rejected!
  const uiOnlyReg = await authorizer.registerOwner({
    ownerInstanceId: "forged:lab.ui-only@1.0.0",
    moduleId: "lab.ui-only",
    version: "1.0.0",
    capabilities: ["serial"],
    webContentsId: event.sender.id,
  });
  assert.equal(uiOnlyReg.ok, false);
  assert.equal(uiOnlyReg.error, "serial_capability_not_declared");

  const uiOnlyLease = await bridge.requestLease(event, { ownerInstanceId: "forged:lab.ui-only@1.0.0" });
  assert.equal(uiOnlyLease.status, "error");
  assert.equal(uiOnlyLease.error, "serial_owner_unauthorized");

  // 2. Serial-capable plugin gets a host-minted ownerInstanceId (ignoring renderer-proposed ID)
  const meterReg = await authorizer.registerOwner({
    ownerInstanceId: "renderer-invented-id",
    moduleId: "lab.meter",
    version: "1.0.0",
    capabilities: ["serial"],
    webContentsId: event.sender.id,
  });
  assert.equal(meterReg.ok, true);
  assert.notEqual(meterReg.ownerInstanceId, "renderer-invented-id");
  assert.ok(meterReg.ownerInstanceId.startsWith("host-serial:lab.meter@1.0.0:"));

  // Renderer-invented ID is rejected; host-minted ID succeeds for direct plugin lease
  const forgedLease = await bridge.requestLease(event, { ownerInstanceId: "renderer-invented-id" });
  assert.equal(forgedLease.status, "error");
  assert.equal(forgedLease.error, "serial_owner_unauthorized");

  const directLease = await bridge.requestLease(event, { ownerInstanceId: meterReg.ownerInstanceId });
  assert.equal(directLease.status, "leased");
  assert.equal((await bridge.openLease(event, directLease.leaseHandle)).status, "ok");

  // 3. Another webContents cannot revoke this owner; owning webContents can
  const wrongRevoke = authorizer.revokeOwner(meterReg.ownerInstanceId, { webContentsId: otherEvent.sender.id });
  assert.equal(wrongRevoke.ok, false);
  assert.equal(wrongRevoke.error, "serial_owner_webcontents_mismatch");

  const okRevoke = authorizer.revokeOwner(meterReg.ownerInstanceId, { webContentsId: event.sender.id });
  assert.equal(okRevoke.ok, true);
  await bridge.releaseOwnerByHost(meterReg.ownerInstanceId, "owner_revoked");
  await bridge.dispose();
});

for (const acknowledgeClose of [false, true]) test(`stuck worker holds lock until real exit (close ACK: ${acknowledgeClose})`, async () => {
  const { win, event } = makeTrustedWindowAndEvent(42);
  let stuckWorkerChild = null;
  let spawnCount = 0;

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
    pickPort: async (_ev, ports) => ports[0].path,
    platform: "win32",
    operationMs: 40,
    spawnWorker: () => {
      spawnCount += 1;
      const isOpenWorker = spawnCount === 2;
      const child = new FakeChildProcess(
        (msg, c) => {
          if (msg.command === "list") {
            queueMicrotask(() => c.emit("message", {
              requestId: msg.requestId,
              command: "list",
              ok: true,
              value: [{ path: "COM1", manufacturer: "Lab" }],
            }));
          } else if (msg.command === "open") {
            queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
          } else if (msg.command === "close" && acknowledgeClose) {
            queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
          }
        },
        { autoEmitExit: !isOpenWorker },
      );
      if (isOpenWorker) stuckWorkerChild = child;
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  const leased = await bridge.requestLease(event, { ownerInstanceId: "plugin:stuck" });
  assert.equal(leased.status, "leased");
  assert.equal((await bridge.openLease(event, leased.leaseHandle)).status, "ok");

  // With or without close ACK, kill() does NOT emit exit -> MUST report faulted, NOT release COM1!
  const closeRes = await bridge.closeLease(event, leased.leaseHandle);
  assert.equal(closeRes.status, "error");
  assert.equal(closeRes.error, "port_faulted_worker_stuck");

  // Attempting to lease COM1 again while worker hasn't exited MUST fail with port_faulted_worker_stuck!
  const blockedAgain = await bridge.requestLease(event, { ownerInstanceId: "plugin:next" });
  assert.equal(blockedAgain.status, "error");
  assert.equal(blockedAgain.error, "port_faulted_worker_stuck");

  // Once the OS process actually emits `exit`, COM1 lock releases cleanly!
  stuckWorkerChild.emit("exit", 1);
  await new Promise((r) => setTimeout(r, 15));
  const afterRealExit = await bridge.requestLease(event, { ownerInstanceId: "plugin:next" });
  assert.equal(afterRealExit.status, "leased");
  await bridge.dispose();
});

test("R3 P1-04: pauseLease + handoffLease + resumeLease preserves abc->def->ghi->jkl with zero loss", async () => {
  const { wc, win, event } = makeTrustedWindowAndEvent(43);
  let openChild = null;
  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
    pickPort: async (_ev, ports) => ports[0].path,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/ttyUSB9", manufacturer: "Lab" }],
          }));
        } else if (msg.command === "open") {
          openChild = c;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "close") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  const leased = await bridge.requestLease(event, { ownerInstanceId: "host.hardware-probe" });
  assert.equal((await bridge.openLease(event, leased.leaseHandle)).status, "ok");

  // Pause old channel first -> worker emits `ghi` while paused -> buffered in main!
  const paused = await bridge.pauseLease(event, leased.leaseHandle);
  assert.equal(paused.status, "ok");
  openChild.emit("message", { type: "data", data: Buffer.from("ghi") });

  // Handoff with trailing `abcdef` -> main preserves `[abcdef, ghi]` in exact FIFO order!
  const handoff = await bridge.handoffLease(event, leased.leaseHandle, {
    nextOwnerInstanceId: "registry:lab.meter@1.0.0#g1",
    trailingBytes: new Uint8Array(Buffer.from("abcdef")),
  });
  assert.equal(handoff.status, "ok");

  const nextChannel = leaseEventChannel(handoff.leaseHandle);
  const received = [];
  const prevSend = wc.send.bind(wc);
  wc.send = (ch, payload) => {
    prevSend(ch, payload);
    if (ch === nextChannel && payload.type === "data") {
      received.push(Buffer.from(payload.data).toString("utf8"));
    }
  };

  const resumed = await bridge.resumeLease(event, handoff.leaseHandle);
  assert.equal(resumed.status, "ok");
  openChild.emit("message", { type: "data", data: Buffer.from("jkl") });

  assert.equal(received.join(""), "abcdefghijkl");
  await bridge.dispose();
});

test("R5 P1-02: revoking owner while port picker dialog is open cancels pending request and blocks lease/open", async () => {
  const { win, event } = makeTrustedWindowAndEvent(51);
  const authorizer = createHostSerialOwnerAuthorizer({
    probeOwnerId: "host.hardware-probe",
    issueHostOwnerId: true,
    verifyPluginOwner: async () => ({ ok: true, grantedCapabilities: ["serial"] }),
  });

  const reg = await authorizer.registerOwner({
    moduleId: "lab.meter",
    version: "1.0.0",
    webContentsId: event.sender.id,
  });
  assert.equal(reg.ok, true);
  const ownerId = reg.ownerInstanceId;

  let resolvePicker;
  let pickerSignalAborted = false;
  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: authorizer.authorizeOwner,
    pickPort: async (_ev, ports, signal) => {
      signal.addEventListener("abort", () => {
        pickerSignalAborted = true;
      });
      return new Promise((resolve) => {
        resolvePicker = () => resolve({ status: "selected", path: ports[0].path });
      });
    },
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/ttyUSB51", manufacturer: "Lab" }],
          }));
        } else if (msg.command === "open") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "close") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  // Start requestLease; it will pause inside pickPort
  const leasePromise = bridge.requestLease(event, { ownerInstanceId: ownerId });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(typeof resolvePicker, "function");

  // Revoke owner BEFORE picker returns!
  assert.equal(authorizer.revokeOwner(ownerId, { webContentsId: event.sender.id }).ok, true);
  await bridge.releaseOwnerByHost(ownerId, "owner_revoked");
  assert.equal(pickerSignalAborted, true);

  // Now picker resolves with the port path -> MUST still reject as serial_owner_unauthorized!
  resolvePicker();
  const leaseResult = await leasePromise;
  assert.equal(leaseResult.status, "error");
  assert.equal(leaseResult.error, "serial_owner_unauthorized");
  assert.equal(leaseResult.leaseHandle, undefined);

  const statusAfter = await bridge.getStatus(event);
  assert.equal(statusAfter.activeLeaseCount, 0);

  // Also test revoking AFTER requestLease succeeds but BEFORE openLease
  const reg2 = await authorizer.registerOwner({
    moduleId: "lab.meter",
    version: "1.0.0",
    webContentsId: event.sender.id,
  });
  const ownerId2 = reg2.ownerInstanceId;
  const leasePromise2 = bridge.requestLease(event, { ownerInstanceId: ownerId2 });
  await new Promise((r) => setTimeout(r, 15));
  resolvePicker();
  const leased2 = await leasePromise2;
  assert.equal(leased2.status, "leased");

  // Revoke in authorizer without calling releaseOwnerByHost -> openLease MUST re-verify and reject!
  assert.equal(authorizer.revokeOwner(ownerId2, { webContentsId: event.sender.id }).ok, true);
  const open2 = await bridge.openLease(event, leased2.leaseHandle);
  assert.equal(open2.status, "error");
  assert.equal(open2.error, "serial_owner_unauthorized");
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);

  await bridge.dispose();
});

test("R5 P1-05: production port picker distinguishes no_ports, all_ports_busy, cancelled, and selected", async () => {
  const { win, event } = makeTrustedWindowAndEvent(52);
  let availablePorts = [];
  let dialogCalls = 0;
  let dialogResponse = 0;

  const picker = createNativeSerialPortPicker({
    getLang: () => "zh",
    showMessageBox: async () => {
      dialogCalls += 1;
      return { response: dialogResponse };
    },
  });

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: () => ({ ok: true }),
    pickPort: picker,
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: availablePorts,
          }));
        } else if (msg.command === "open") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "close") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  // 1. Empty port list -> no dialog, returns serial_no_ports (NOT cancelled!)
  availablePorts = [];
  const noPorts = await bridge.requestLease(event, { ownerInstanceId: "plugin:a" });
  assert.equal(dialogCalls, 0);
  assert.equal(noPorts.status, "error");
  assert.equal(noPorts.error, "serial_no_ports");

  // 2. Single port available, user clicks Cancel (button index 1) -> dialog once, returns cancelled
  availablePorts = [{ path: "/dev/ttyUSB52", manufacturer: "Lab" }];
  dialogResponse = 1; // Cancel button
  const cancelled = await bridge.requestLease(event, { ownerInstanceId: "plugin:a" });
  assert.equal(dialogCalls, 1);
  assert.equal(cancelled.status, "cancelled");

  // 3. Single port available, user selects it (button index 0) -> leased
  dialogResponse = 0;
  const leased = await bridge.requestLease(event, { ownerInstanceId: "plugin:a" });
  assert.equal(dialogCalls, 2);
  assert.equal(leased.status, "leased");

  // 4. Same single port is now occupied -> second request gets serial_all_ports_busy, NO dialog!
  const allBusy = await bridge.requestLease(event, { ownerInstanceId: "plugin:b" });
  assert.equal(dialogCalls, 2);
  assert.equal(allBusy.status, "error");
  assert.equal(allBusy.error, "serial_all_ports_busy");

  await bridge.dispose();
});

test("R6 P1-02: revoking owner while async catalog re-verification is pending blocks post-pick lease mint, openLease, and handoffLease", async () => {
  const { win, event } = makeTrustedWindowAndEvent(61);
  let verifyHold = null;
  let verifyCount = 0;
  let holdOnCall = -1;
  let releaseVerify = null;
  const workerCommands = [];

  const authorizer = createHostSerialOwnerAuthorizer({
    issueHostOwnerId: true,
    verifyPluginOwner: async () => {
      verifyCount += 1;
      if (verifyCount === holdOnCall) {
        await new Promise((resolve) => {
          releaseVerify = resolve;
          verifyHold?.();
        });
      }
      return { ok: true, grantedCapabilities: ["serial", "ui"] };
    },
  });

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: authorizer.authorizeOwner,
    pickPort: async () => "/dev/ttyUSB61",
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        workerCommands.push(msg.command);
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/ttyUSB61", manufacturer: "Lab" }],
          }));
        } else if (msg.command === "open") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "write") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "write", ok: true }));
        } else if (msg.command === "close") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  // --- Case 1: Revoke while post-picker catalog re-verification is suspended ---
  const reg1 = await authorizer.registerOwner({
    moduleId: "lab.meter",
    version: "1.0.0",
    webContentsId: event.sender.id,
  });
  assert.equal(reg1.ok, true);
  // verifyCount is 1 (register). requestLease calls verify at entry (2) and post-pick (3).
  holdOnCall = verifyCount + 2;
  const enteredPostPick = new Promise((r) => { verifyHold = r; });
  const req1Promise = bridge.requestLease(event, { ownerInstanceId: reg1.ownerInstanceId });
  await enteredPostPick;

  assert.equal(authorizer.revokeOwner(reg1.ownerInstanceId, { webContentsId: event.sender.id }).ok, true);
  await bridge.releaseOwnerByHost(reg1.ownerInstanceId, "owner_revoked");
  // Confirm new request with same ID is already rejected
  const checkRevoked1 = await bridge.requestLease(event, { ownerInstanceId: reg1.ownerInstanceId });
  assert.equal(checkRevoked1.status, "error");
  assert.equal(checkRevoked1.error, "serial_owner_unauthorized");

  // Now resolve the stale valid catalog response
  releaseVerify();
  const res1 = await req1Promise;
  assert.equal(res1.status, "error");
  assert.equal(res1.error, "serial_owner_unauthorized");
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);

  // --- Case 2: Revoke while openLease catalog re-verification is suspended ---
  holdOnCall = -1;
  const reg2 = await authorizer.registerOwner({
    moduleId: "lab.meter",
    version: "1.0.0",
    webContentsId: event.sender.id,
  });
  assert.equal(reg2.ok, true);
  const leased2 = await bridge.requestLease(event, { ownerInstanceId: reg2.ownerInstanceId });
  assert.equal(leased2.status, "leased");

  workerCommands.length = 0;
  holdOnCall = verifyCount + 1;
  const enteredOpenVerify = new Promise((r) => { verifyHold = r; });
  const open2Promise = bridge.openLease(event, leased2.leaseHandle, { baudRate: 115200 });
  await enteredOpenVerify;

  assert.equal(authorizer.revokeOwner(reg2.ownerInstanceId, { webContentsId: event.sender.id }).ok, true);
  await bridge.releaseOwnerByHost(reg2.ownerInstanceId, "owner_revoked");
  releaseVerify();

  const open2Res = await open2Promise;
  assert.equal(open2Res.status, "error");
  assert.equal(open2Res.error, "serial_owner_unauthorized");
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);
  assert.equal(workerCommands.includes("open"), false, "worker must never receive open after revocation");

  // --- Case 3: Revoke while handoffLease catalog re-verification is suspended ---
  holdOnCall = -1;
  const reg3 = await authorizer.registerOwner({
    moduleId: "lab.meter",
    version: "1.0.0",
    webContentsId: event.sender.id,
  });
  assert.equal(reg3.ok, true);
  const probeLease = await bridge.requestLease(event, { ownerInstanceId: "host.hardware-probe" });
  assert.equal(probeLease.status, "leased");
  assert.equal((await bridge.openLease(event, probeLease.leaseHandle, { baudRate: 115200 })).status, "ok");
  assert.equal((await bridge.pauseLease(event, probeLease.leaseHandle)).status, "ok");

  workerCommands.length = 0;
  holdOnCall = verifyCount + 1;
  const enteredHandoffVerify = new Promise((r) => { verifyHold = r; });
  const handoffPromise = bridge.handoffLease(event, probeLease.leaseHandle, {
    nextOwnerInstanceId: reg3.ownerInstanceId,
  });
  await enteredHandoffVerify;

  assert.equal(authorizer.revokeOwner(reg3.ownerInstanceId, { webContentsId: event.sender.id }).ok, true);
  await bridge.releaseOwnerByHost(reg3.ownerInstanceId, "owner_revoked");
  releaseVerify();

  const handoffRes = await handoffPromise;
  assert.equal(handoffRes.status, "error");
  assert.equal(handoffRes.error, "serial_owner_unauthorized");
  assert.equal(handoffRes.leaseHandle, undefined);
  assert.equal(workerCommands.includes("write"), false);

  // Immediately upon aborted handoff return (NO manual closeLease!), lease must be released:
  // activeLeaseCount === 0, stale host probe handle cannot write, and port can be reselected immediately.
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);
  const staleProbeWrite = await bridge.writeLease(
    event,
    probeLease.leaseHandle,
    new Uint8Array([0x01, 0x02, 0x03]),
  );
  assert.equal(staleProbeWrite.status, "error");
  assert.equal(staleProbeWrite.error, "invalid_lease");
  assert.equal(workerCommands.includes("write"), false);

  const immediateReselect = await bridge.requestLease(event, { ownerInstanceId: "host.hardware-probe" });
  assert.equal(immediateReselect.status, "leased");
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 1);
  await bridge.closeLease(event, immediateReselect.leaseHandle);
  assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);
  await bridge.dispose();
});

test("R8 P1: concurrent handoff A failure after B takes over never closes or releases B's lease (all revoke and auth-failure timings)", async () => {
  const { wc, win, event } = makeTrustedWindowAndEvent(62);
  const pendingVerifies = new Map();
  let holdModuleId = null;
  let workerCloseCount = 0;

  const authorizer = createHostSerialOwnerAuthorizer({
    issueHostOwnerId: true,
    verifyPluginOwner: async ({ moduleId }) => {
      if (holdModuleId && moduleId === holdModuleId) {
        holdModuleId = null;
        return await new Promise((resolve) => {
          const entry = pendingVerifies.get(moduleId);
          pendingVerifies.set(moduleId, { resolve, onEntered: entry?.onEntered });
          entry?.onEntered?.();
        });
      }
      return { ok: true, grantedCapabilities: ["serial", "ui"] };
    },
  });

  const bridge = createNativeSerialBridge({
    isTrustedIpcSender: (ev) => isTrustedMainFrameSender(ev, win, TRUSTED_URL),
    authorizeOwner: authorizer.authorizeOwner,
    pickPort: async () => "/dev/ttyUSB62",
    spawnWorker: () => {
      const child = new FakeChildProcess((msg, c) => {
        if (msg.command === "list") {
          queueMicrotask(() => c.emit("message", {
            requestId: msg.requestId,
            command: "list",
            ok: true,
            value: [{ path: "/dev/ttyUSB62", manufacturer: "Lab" }],
          }));
        } else if (msg.command === "open") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "open", ok: true }));
        } else if (msg.command === "write") {
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "write", ok: true }));
        } else if (msg.command === "close") {
          workerCloseCount += 1;
          queueMicrotask(() => c.emit("message", { requestId: msg.requestId, command: "close", ok: true }));
        }
      });
      queueMicrotask(() => child.emit("message", { type: "ready" }));
      return child;
    },
  });

  async function runConcurrentScenario({ revokeBeforeB, aVerifyResult }) {
    wc.sent.length = 0;
    workerCloseCount = 0;

    const regA = await authorizer.registerOwner({
      moduleId: "lab.meter.a",
      version: "1.0.0",
      webContentsId: event.sender.id,
    });
    const regB = await authorizer.registerOwner({
      moduleId: "lab.meter.b",
      version: "1.0.0",
      webContentsId: event.sender.id,
    });
    assert.equal(regA.ok, true);
    assert.equal(regB.ok, true);

    const probeLease = await bridge.requestLease(event, { ownerInstanceId: "host.hardware-probe" });
    assert.equal(probeLease.status, "leased");
    assert.equal((await bridge.openLease(event, probeLease.leaseHandle, { baudRate: 115200 })).status, "ok");
    assert.equal((await bridge.pauseLease(event, probeLease.leaseHandle)).status, "ok");

    // 1. Start A handoff and suspend its catalog re-verification.
    let onEnteredA = null;
    const enteredA = new Promise((r) => { onEnteredA = r; });
    pendingVerifies.set("lab.meter.a", { onEntered: onEnteredA, resolve: null });
    holdModuleId = "lab.meter.a";
    const handoffAPromise = bridge.handoffLease(event, probeLease.leaseHandle, {
      nextOwnerInstanceId: regA.ownerInstanceId,
    });
    await enteredA;

    if (revokeBeforeB) {
      // Timing 2: revoke A BEFORE B takes over.
      assert.equal(authorizer.revokeOwner(regA.ownerInstanceId, { webContentsId: event.sender.id }).ok, true);
      await bridge.releaseOwnerByHost(regA.ownerInstanceId, "owner_revoked");
    }

    // 2. B takes over the same probe lease, resumes, and writes successfully.
    const handoffB = await bridge.handoffLease(event, probeLease.leaseHandle, {
      nextOwnerInstanceId: regB.ownerInstanceId,
    });
    assert.equal(handoffB.status, "ok");
    assert.ok(handoffB.leaseHandle);
    assert.equal((await bridge.resumeLease(event, handoffB.leaseHandle)).status, "ok");
    assert.equal(
      (await bridge.writeLease(event, handoffB.leaseHandle, new Uint8Array([0x11, 0x22]))).status,
      "ok",
    );

    if (!revokeBeforeB) {
      // Timing 1: revoke A AFTER B has taken over and written.
      assert.equal(authorizer.revokeOwner(regA.ownerInstanceId, { webContentsId: event.sender.id }).ok, true);
      await bridge.releaseOwnerByHost(regA.ownerInstanceId, "owner_revoked");
      assert.equal(
        (await bridge.writeLease(event, handoffB.leaseHandle, new Uint8Array([0x33]))).status,
        "ok",
      );
    }

    // 3. Resolve A's suspended catalog verification.
    pendingVerifies.get("lab.meter.a").resolve(aVerifyResult);
    const handoffARes = await handoffAPromise;
    assert.equal(handoffARes.status, "error");
    assert.equal(handoffARes.error, "serial_owner_unauthorized");

    // 4. B's lease MUST remain alive, activeLeaseCount === 1, 0 worker close, no closed event on B, B still writable.
    assert.equal((await bridge.getStatus(event)).activeLeaseCount, 1);
    assert.equal(workerCloseCount, 0);
    const bChannel = leaseEventChannel(handoffB.leaseHandle);
    const bClosedEvents = wc.sent.filter(
      (item) => item.channel === bChannel && item.payload?.type === "closed",
    );
    assert.equal(bClosedEvents.length, 0, "B must never receive closed from A's late failure");
    assert.equal(
      (await bridge.writeLease(event, handoffB.leaseHandle, new Uint8Array([0x44, 0x55]))).status,
      "ok",
      "B must remain writable after A's late failure",
    );

    // Cleanup for next scenario
    assert.equal((await bridge.closeLease(event, handoffB.leaseHandle)).status, "ok");
    assert.equal((await bridge.getStatus(event)).activeLeaseCount, 0);
    authorizer.revokeOwner(regB.ownerInstanceId, { webContentsId: event.sender.id });
  }

  // Timing 1: A suspended -> B takes over & writes -> revoke A -> A valid catalog returns
  await runConcurrentScenario({
    revokeBeforeB: false,
    aVerifyResult: { ok: true, grantedCapabilities: ["serial", "ui"] },
  });

  // Timing 2: A suspended -> revoke A -> B takes over & writes -> A valid catalog returns
  await runConcurrentScenario({
    revokeBeforeB: true,
    aVerifyResult: { ok: true, grantedCapabilities: ["serial", "ui"] },
  });

  // Timing 3: A suspended -> B takes over & writes -> A catalog returns !auth.ok
  await runConcurrentScenario({
    revokeBeforeB: false,
    aVerifyResult: { ok: false, error: "serial_owner_unauthorized" },
  });

  await bridge.dispose();
});

test("evaluateInstalledSerialPluginOwner authorizes active installed serial plugins from post-#450 /v3/catalog payloads", async () => {
  // Exact /api/workshop/v1/v3/catalog snapshot shape after PR #450:
  // no intact / package_sha256 / manifest_sha256 / effective_revocations fields,
  // and works offline (verified: false, index: null) and for local/registry/github sources.
  const offlineCatalog = {
    verified: false,
    last_verified_at: null,
    host_native_api: "1.0.0",
    host_lumina_version: "2.0.1",
    index: null,
    installed: {
      "kolvum.box-s1": {
        module_id: "kolvum.box-s1",
        version: "0.1.0",
        source: "registry",
        enabled: true,
        hardware_models: ["kolvum.box-s1"],
        required_capabilities: ["serial", "materials", "ui"],
        entry: "index.js",
        last_verified_at: null,
      },
      "community.local-box": {
        module_id: "community.local-box",
        version: "0.2.0",
        source: "local",
        enabled: true,
        hardware_models: ["community.local-box"],
        required_capabilities: ["serial", "ui"],
        entry: "index.js",
        last_verified_at: null,
      },
      "community.ui-only": {
        module_id: "community.ui-only",
        version: "1.0.0",
        source: "registry",
        enabled: true,
        hardware_models: [],
        required_capabilities: ["ui"],
        entry: "index.js",
        last_verified_at: null,
      },
      "community.disabled-box": {
        module_id: "community.disabled-box",
        version: "0.1.0",
        source: "registry",
        enabled: false,
        hardware_models: ["community.disabled-box"],
        required_capabilities: ["serial", "ui"],
        entry: "index.js",
        last_verified_at: null,
      },
    },
  };

  assert.deepEqual(
    evaluateInstalledSerialPluginOwner(offlineCatalog, {
      moduleId: "kolvum.box-s1",
      version: "0.1.0",
    }),
    { ok: true, grantedCapabilities: ["serial", "materials", "ui"] },
  );

  assert.deepEqual(
    evaluateInstalledSerialPluginOwner(offlineCatalog, {
      moduleId: "community.local-box",
      version: "0.2.0",
    }),
    { ok: true, grantedCapabilities: ["serial", "ui"] },
  );

  assert.deepEqual(
    evaluateInstalledSerialPluginOwner(offlineCatalog, {
      moduleId: "community.ui-only",
      version: "1.0.0",
    }),
    { ok: false, error: "serial_capability_not_declared" },
  );
  assert.deepEqual(
    evaluateInstalledSerialPluginOwner(offlineCatalog, {
      moduleId: "community.disabled-box",
      version: "0.1.0",
    }),
    { ok: false, error: "serial_owner_not_active" },
  );
  assert.deepEqual(
    evaluateInstalledSerialPluginOwner(offlineCatalog, {
      moduleId: "kolvum.box-s1",
      version: "0.9.9",
    }),
    { ok: false, error: "serial_owner_not_active" },
  );
  assert.deepEqual(
    evaluateInstalledSerialPluginOwner(null, {
      moduleId: "kolvum.box-s1",
      version: "0.1.0",
    }),
    { ok: false, error: "catalog_unavailable" },
  );

  const authorizer = createHostSerialOwnerAuthorizer({
    probeOwnerId: "host.hardware-probe",
    issueHostOwnerId: true,
    verifyPluginOwner: async ({ moduleId, version }) =>
      evaluateInstalledSerialPluginOwner(offlineCatalog, { moduleId, version }),
  });
  const reg = await authorizer.registerOwner({
    moduleId: "kolvum.box-s1",
    version: "0.1.0",
    webContentsId: 42,
  });
  assert.equal(reg.ok, true);
  assert.ok(reg.ownerInstanceId.startsWith("host-serial:kolvum.box-s1@0.1.0:"));
  const auth = await authorizer.authorizeOwner({
    ownerInstanceId: reg.ownerInstanceId,
    webContentsId: 42,
  });
  assert.equal(auth.ok, true);
});
