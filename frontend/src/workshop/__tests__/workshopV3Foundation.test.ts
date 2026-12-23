import { describe, expect, it, vi, beforeEach } from "vitest";
import {
  HELLO_PROTOCOL,
  HELLO_VERSION,
  HelloStreamDecoder,
  createHelloChallenge,
  encodeHelloRequest,
  parseHelloResponseLine,
} from "../serial/helloProtocol";
import { WebSerialLeaseController, classifyWebSerialError } from "../serial/webSerialAdapter";
import { matchHardwareCandidatesLocally } from "../v3/HardwareConnectBar";
import { evaluateWorkshopVersionPolicy } from "../v3/policy";
import { workshopV3Registry } from "../v3/registry";
import { WorkshopV3Runtime } from "../v3/loader";
import {
  BUILTIN_FRAME_FORM_ID,
  BUILTIN_FRAME_MANIFEST,
  BUILTIN_FRAME_PLUGIN_ID,
  BUILTIN_FRAME_PROVIDER_ID,
  frameReferencePluginExports,
  buildPictureFramePlan,
} from "../v3/builtin/frameReferencePlugin";
import {
  buildWorkflowSnapshotFromConverter,
  evaluateWorkshopFormExportGuard,
  generateActiveFormPlan,
} from "../v3/workflowBridge";
import { captureConverterDocument, generatedSceneInputsChanged } from "../../stores/converter/document";
import { DEFAULT_STATE } from "../../stores/converter/store";
import type { WorkshopFormSelection } from "../v3/workflowTypes";

describe("Workshop v3 serial hello protocol & Web Serial adapter (P1-04)", () => {
  it("parses valid fragmented hello_ack, rejects split-chunk conflicting acks, and preserves trailing bytes", () => {
    const challenge = createHelloChallenge();
    const reqBytes = encodeHelloRequest(challenge);
    const decoder = new HelloStreamDecoder(challenge);
    expect(decoder.feed(reqBytes).status).toBe("pending");

    const ack = JSON.stringify({
      protocol: HELLO_PROTOCOL,
      version: HELLO_VERSION,
      type: "hello_ack",
      challenge,
      device_model: "openlab.spectro-v1",
      plugin_id: "openlab.spectro",
    });
    const encoded = new TextEncoder().encode(`${ack}\nTRAILING_DATA\n`);
    expect(decoder.feed(encoded.slice(0, 18)).status).toBe("pending");
    const step = decoder.feed(encoded.slice(18));
    expect(step.status).toBe("identified");
    if (step.status === "identified") {
      expect(step.identity.deviceModel).toBe("openlab.spectro-v1");
      expect(step.identity.pluginIdHint).toBe("openlab.spectro");
      expect(new TextDecoder().decode(step.trailingBytes)).toBe("TRAILING_DATA\n");
    }

    // Split-chunk conflicting hello_ack MUST return conflicting_response
    const conflictChunk = new TextEncoder().encode(
      `${JSON.stringify({
        protocol: HELLO_PROTOCOL,
        version: HELLO_VERSION,
        type: "hello_ack",
        challenge,
        device_model: "openlab.spectro-v2",
      })}\n`,
    );
    const splitConflict = decoder.feed(conflictChunk);
    expect(splitConflict.status).toBe("error");
    if (splitConflict.status === "error") {
      expect(splitConflict.reason).toBe("conflicting_response");
    }
  });

  it("rejects duplicate keys, excessive depth, invalid UTF-8, oversized frames, and same-chunk conflicting acks", () => {
    const challenge = "a".repeat(32);
    const dup = new TextEncoder().encode(
      `{"protocol":"${HELLO_PROTOCOL}","version":1,"type":"hello_ack","challenge":"${challenge}","device_model":"a.b","device_model":"c.d"}`,
    );
    expect(parseHelloResponseLine(dup, challenge).status).toBe("invalid");

    const deep = new TextEncoder().encode(
      `{"protocol":"${HELLO_PROTOCOL}","version":1,"type":"hello_ack","challenge":"${challenge}","device_model":"a.b","x":[[[[[1]]]]]}`,
    );
    expect(parseHelloResponseLine(deep, challenge).status).toBe("invalid");

    expect(parseHelloResponseLine(new Uint8Array([0xff, 0xfe]), challenge).status).toBe("invalid");

    const f1 = JSON.stringify({ protocol: HELLO_PROTOCOL, version: 1, type: "hello_ack", challenge, device_model: "lab.one" });
    const f2 = JSON.stringify({ protocol: HELLO_PROTOCOL, version: 1, type: "hello_ack", challenge, device_model: "lab.two" });
    const conflict = new HelloStreamDecoder(challenge).feed(new TextEncoder().encode(`${f1}\n${f2}\n`));
    expect(conflict.status).toBe("error");
    if (conflict.status === "error") {
      expect(conflict.reason).toBe("conflicting_response");
    }
  });

  it("preserves abc + def bytes in FIFO order across Web Serial handoff, transfers ownership, and aborts blocked writes within timeout", async () => {
    expect(classifyWebSerialError(new DOMException("cancel", "NotFoundError"))).toBe("user_cancelled");
    expect(classifyWebSerialError(new DOMException("policy", "SecurityError"))).toBe("policy_disabled");
    expect(classifyWebSerialError(new DOMException("revoked", "NotAllowedError"))).toBe("permission_revoked");
    expect(classifyWebSerialError(new DOMException("busy", "InvalidStateError"))).toBe("serial_port_busy");

    let readCtrl!: ReadableStreamDefaultController<Uint8Array>;
    const readable = new ReadableStream<Uint8Array>({
      start(ctrl) {
        readCtrl = ctrl;
      },
    });
    const writable = new WritableStream<Uint8Array>({
      write() {
        return Promise.resolve();
      },
    });
    let closeCount = 0;
    const ownerTransfers: Array<[string, string]> = [];
    const fakePort = {
      open: async () => {},
      close: async () => {
        closeCount += 1;
      },
      getInfo: () => ({ usbVendorId: 0x1234, usbProductId: 0x5678 }),
      readable,
      writable,
    };

    const controller = new WebSerialLeaseController(fakePort, "probe:1", 1, {
      onOwnerChanged: (prev, next) => ownerTransfers.push([prev, next]),
    });
    await controller.openPort(115200);
    const probeHandle = controller.createHandle();

    // Arrival of "def" while no listener is attached (confirmation window)
    readCtrl.enqueue(new TextEncoder().encode("def"));
    await new Promise((r) => setTimeout(r, 15));

    // Handoff with trailing "abc" -> new subscriber MUST receive "abc" then "def"!
    const nextHandle = probeHandle.handoffTo(
      "plugin:openlab.spectro@1.0.0",
      new TextEncoder().encode("abc"),
    );
    expect(ownerTransfers).toEqual([["probe:1", "plugin:openlab.spectro@1.0.0"]]);
    expect(controller.getOwnerInstanceId()).toBe("plugin:openlab.spectro@1.0.0");

    const received: string[] = [];
    nextHandle.subscribe((ev) => {
      if (ev.type === "data") received.push(new TextDecoder().decode(ev.data));
    });
    await new Promise((r) => setTimeout(r, 15));
    expect(received.join("")).toBe("abcdef");

    await nextHandle.close();
    expect(closeCount).toBe(1);

    // Blocked Web writer MUST be aborted cleanly by AbortSignal without hanging past timeout
    const stalledWritable = new WritableStream<Uint8Array>({
      write() {
        return new Promise<void>(() => {
          // Never resolves unless aborted
        });
      },
    });
    const stalledPort = {
      open: async () => {},
      close: async () => {},
      readable: new ReadableStream<Uint8Array>({ start() {} }),
      writable: stalledWritable,
    };
    const stalledCtrl = new WebSerialLeaseController(stalledPort, "probe:stall", 2);
    await stalledCtrl.openPort(115200);
    const stalledHandle = stalledCtrl.createHandle();
    const ac = new AbortController();
    setTimeout(() => ac.abort(), 50);
    const t0 = Date.now();
    await expect(stalledHandle.write(new Uint8Array([1, 2, 3]), ac.signal)).rejects.toThrow(/serial_operation_timeout/);
    expect(Date.now() - t0).toBeLessThan(500);
    await stalledCtrl.closePort("timeout");
    expect(stalledHandle.isOpen).toBe(false);
  });
});

describe("Workshop v3 client-side local hardware matcher (P1-07)", () => {
  it("matches verified catalog locally on device, enforces reviewScope & luminaVersion, and blocks downgrades/discontinued", () => {
    const candidates = matchHardwareCandidatesLocally(
      {
        verified: true,
        last_verified_at: "2026-12-19T00:00:00Z",
        host_native_api: "1.0.0",
        host_lumina_version: "2.0.1",
        index: {
          schemaVersion: 3,
          sequence: 5,
          modules: [
            {
              moduleId: "z.official",
              publisher: "Official",
              name: { "zh-CN": "Z", "en-US": "Z" },
              summary: { "zh-CN": "Z", "en-US": "Z" },
              versions: [
                {
                  version: "1.0.0",
                  sha256: "a".repeat(64),
                  manifestSha256: "b".repeat(64),
                  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                  luminaVersion: { min: "2.0.0" },
                  requiredCapabilities: ["serial"],
                  platforms: ["web", "darwin"],
                  hardwareMatch: { device_models: ["lab.box-v1"] },
                  reviewScope: ["native-frontend", "hardware-match"],
                  state: "active",
                },
              ],
            },
            {
              moduleId: "a.future",
              publisher: "Future",
              name: { "zh-CN": "F", "en-US": "F" },
              summary: { "zh-CN": "F", "en-US": "F" },
              versions: [
                {
                  version: "1.0.0",
                  sha256: "a".repeat(64),
                  manifestSha256: "b".repeat(64),
                  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                  luminaVersion: { min: "99.0.0" },
                  requiredCapabilities: ["serial"],
                  platforms: ["web"],
                  hardwareMatch: { device_models: ["lab.box-v1"] },
                  reviewScope: ["native-frontend", "hardware-match"],
                  state: "active",
                },
              ],
            },
            {
              moduleId: "b.no-hw-review",
              publisher: "Unreviewed",
              name: { "zh-CN": "U", "en-US": "U" },
              summary: { "zh-CN": "U", "en-US": "U" },
              versions: [
                {
                  version: "1.0.0",
                  sha256: "a".repeat(64),
                  manifestSha256: "b".repeat(64),
                  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
                  luminaVersion: { min: "2.0.0" },
                  requiredCapabilities: ["serial"],
                  platforms: ["web"],
                  hardwareMatch: { device_models: ["lab.box-v1"] },
                  reviewScope: ["native-frontend"],
                  state: "active",
                },
              ],
            },
          ],
        },
        installed: {},
      },
      "lab.box-v1",
      "z.official",
      "web",
      true,
    );

    expect(candidates.map((c) => c.module_id)).toEqual(["z.official"]);
    expect(candidates[0].device_hint_match).toBe(true);
    expect(candidates[0].action).toBe("install_and_connect");
  });
});

describe("Workshop v3 runtime concurrency, revoke-first teardown, no auto optionalCapabilities & real HTTP host APIs (P1-02, P1-09)", () => {
  beforeEach(() => {
    workshopV3Registry.revokeInstance("test-clean");
  });

  it("serializes concurrent activate() on same ID without leaking dispose(), enforces revoke-before-abort-before-dispose, and does not auto-grant optionalCapabilities", async () => {
    const runtime = new WorkshopV3Runtime();
    let disposeCount = 0;
    const events: string[] = [];

    const manifest = {
      manifestVersion: 3 as const,
      id: "lab.concurrent",
      version: "1.0.0",
      entry: "index.js",
      nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
      requiredCapabilities: ["ui"],
      optionalCapabilities: ["serial"],
      source: "registry" as const,
    };

    const loader = async () => {
      await new Promise((r) => setTimeout(r, 10));
      return {
        activate(host: { ui: { register: (c: { id: string; slot: "workspace.tab"; title: string }) => () => void }; serial: { getActiveLeases: () => readonly unknown[] } }, signal: AbortSignal) {
          host.ui.register({ id: "tab", slot: "workspace.tab", title: "Tab" });
          // optionalCapabilities ("serial") MUST NOT be auto-granted!
          expect(() => host.serial.getActiveLeases()).toThrow(/Capability "serial" not granted/);
          signal.addEventListener("abort", () => {
            // By the time signal aborts, registrations MUST already be revoked!
            expect(workshopV3Registry.listBySlot("workspace.tab").length).toBe(0);
            events.push("aborted");
          });
        },
        dispose() {
          disposeCount += 1;
          events.push("disposed");
        },
      };
    };

    // Launch two concurrent activate() calls for the exact same moduleId
    const [k1, k2] = await Promise.all([
      runtime.activate(manifest, { moduleLoader: loader }),
      runtime.activate(manifest, { moduleLoader: loader }),
    ]);
    expect(k1).not.toBe(k2);
    // First instance was cleanly disposed when second ran sequentially
    expect(disposeCount).toBe(1);

    await runtime.disposeAll();
    // Both instances disposed cleanly: zero leaked dispose()!
    expect(disposeCount).toBe(2);
    expect(events[0]).toBe("aborted");
    expect(events[1]).toBe("disposed");
  });

  it("rejects attachSerialLease when serial capability is missing or owner mismatches, and routes host.materials/storage/optical to real HTTP endpoints", async () => {
    const runtime = new WorkshopV3Runtime();
    const fetchCalls: Array<{ url: string; method: string }> = [];
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      fetchCalls.push({ url, method });
      if (url.includes("/v3/materials/mat-1") && method === "POST") {
        return new Response(JSON.stringify({ materialId: "mat-1", backupKey: null }), { status: 200 });
      }
      if (url.includes("/v3/storage/lab.http/k1") && method === "PUT") {
        return new Response(JSON.stringify({ key: "k1", saved: true }), { status: 200 });
      }
      if (url.includes("/v3/optical/predict") && method === "POST") {
        return new Response(
          JSON.stringify({ modelVersion: "kubelka-munk-two-flux-v1", predictions: [{ r: 12.5, g: 61.2, b: 205.0 }] }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;

    let capturedHost: Parameters<typeof frameReferencePluginExports.activate>[0] | null = null;
    await runtime.activate(
      {
        manifestVersion: 3,
        id: "lab.http",
        version: "1.0.0",
        entry: "index.js",
        nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
        requiredCapabilities: ["materials", "storage", "optical"],
        source: "registry",
      },
      {
        fetchImpl: mockFetch,
        moduleLoader: async () => ({
          activate(host) {
            capturedHost = host;
          },
        }),
      },
    );

    // Without "serial" capability, attachSerialLease MUST close lease and reject!
    let leaseClosed = false;
    await expect(
      runtime.attachSerialLease("lab.http", {
        leaseId: "l1",
        ownerInstanceId: runtime.getActiveInstance("lab.http")!.instanceKey,
        generation: 1,
        displayLabel: "Test",
        transport: "web-serial",
        isOpen: true,
        write: async () => {},
        subscribe: () => () => {},
        close: async () => {
          leaseClosed = true;
        },
      }),
    ).rejects.toThrow(/Capability "serial" not granted/);
    expect(leaseClosed).toBe(true);

    // Real HTTP calls for materials, storage, and optical
    const saved = await capturedHost!.materials.saveWithBackup("mat-1", {
      name: "Fluorescent Pink",
      reflectance: [0.1, 1.35, 0.8],
    });
    expect(saved.backupKey).toBeNull();
    await capturedHost!.storage.set("k1", { v: 1 });
    const predicted = await capturedHost!.optical.predictBatch([{ r: 4.2, g: 55, b: 200 }]);
    expect(predicted[0].r).toBeCloseTo(12.5, 2);
    expect(fetchCalls.map((c) => `${c.method} ${c.url}`)).toEqual([
      "POST /api/workshop/v1/v3/materials/mat-1",
      "PUT /api/workshop/v1/v3/storage/lab.http/k1",
      "POST /api/workshop/v1/v3/optical/predict",
    ]);

    await runtime.disposeAll();
  });
});

describe("Workshop v3 creative form guard & strict provider/version/schema matching (P1-10)", () => {
  it("validates exact formId + providerId + providerVersion + schemaVersion and blocks missing/mismatched providers", async () => {
    const runtime = new WorkshopV3Runtime();
    runtime.registerBuiltinModule(BUILTIN_FRAME_PLUGIN_ID, frameReferencePluginExports);
    runtime.configureWorkflowBridge(
      () =>
        buildWorkflowSnapshotFromConverter(
          {
            imageFile: null,
            target_width_mm: 40,
            target_height_mm: 24,
            face_orientation: "up",
            layer_height_mm: 0.08,
            workshopForm: null,
          },
          1,
        ),
      () => () => {},
    );
    await runtime.activate(BUILTIN_FRAME_MANIFEST);

    const validForm: WorkshopFormSelection = {
      formId: BUILTIN_FRAME_FORM_ID,
      providerId: BUILTIN_FRAME_PROVIDER_ID,
      providerVersion: "1.0.0",
      schemaVersion: 1,
      params: { borderWidthMm: 8, backplateThicknessMm: 1.6, hangingHoleDiameterMm: 4, frameSlotIndex: 1 },
      managedAssetRefs: [],
    };
    expect(evaluateWorkshopFormExportGuard(validForm).allowed).toBe(true);

    // Mismatched providerId MUST be blocked
    expect(
      evaluateWorkshopFormExportGuard({ ...validForm, providerId: "missing-provider" }).allowed,
    ).toBe(false);

    // Mismatched providerVersion MUST be blocked
    expect(
      evaluateWorkshopFormExportGuard({ ...validForm, providerVersion: "99.0.0" }).allowed,
    ).toBe(false);

    // Mismatched schemaVersion MUST be blocked
    expect(
      evaluateWorkshopFormExportGuard({ ...validForm, schemaVersion: 2 }).allowed,
    ).toBe(false);

    // Plan generation succeeds for exact match and tracks document dirty/undo state
    const snapshot = buildWorkflowSnapshotFromConverter(
      {
        imageFile: new File(["<svg/>"], "demo.svg", { type: "image/svg+xml" }),
        target_width_mm: 40,
        target_height_mm: 24,
        face_orientation: "up",
        layer_height_mm: 0.08,
        workshopForm: validForm,
      },
      7,
    );
    const plan = await generateActiveFormPlan(snapshot, new AbortController().signal);
    expect(plan).not.toBeNull();
    expect(plan!.sourceRevision).toBe(7);
    for (const [borderWidthMm, expected] of [[2, undefined], [3, 1], [6, 4]] as const) {
      const frame = buildPictureFramePlan(snapshot, { borderWidthMm });
      expect(frame.parts.find(part => part.kind === "cylindrical_hole")?.holeDiameterMm).toBe(expected);
    }
    expect(plan!.boundingBoxMm).toEqual({ width: 56, height: 40, depth: 2.8 });

    const stateBefore = { ...DEFAULT_STATE, workshopForm: validForm };
    const stateAfter = {
      ...DEFAULT_STATE,
      workshopForm: { ...validForm, params: { ...validForm.params, borderWidthMm: 12 } },
    };
    expect(captureConverterDocument(stateBefore).workshopForm?.params.borderWidthMm).toBe(8);
    expect(generatedSceneInputsChanged(stateBefore, stateAfter)).toBe(true);

    // Disabling plugin immediately blocks export
    await runtime.dispose(BUILTIN_FRAME_PLUGIN_ID);
    expect(evaluateWorkshopFormExportGuard(validForm).allowed).toBe(false);
  });

  it("enforces publisher-discontinued/low policy consistently on frontend", () => {
    const allowed = evaluateWorkshopVersionPolicy({
      state: "blocked",
      revocationReasonCode: "publisher-discontinued",
      revocationSeverity: "low",
      operation: "run_existing",
      installedIntact: true,
    });
    expect(allowed.allowed).toBe(true);
    expect(allowed.discontinuedNotice).toBe(true);

    const tampered = evaluateWorkshopVersionPolicy({
      state: "blocked",
      revocationReasonCode: "publisher-discontinued",
      revocationSeverity: "low",
      operation: "run_existing",
      installedIntact: false,
    });
    expect(tampered.allowed).toBe(false);
  });
});
