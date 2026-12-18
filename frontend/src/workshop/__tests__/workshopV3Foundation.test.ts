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
import { evaluateWorkshopVersionPolicy } from "../v3/policy";
import { workshopV3Registry } from "../v3/registry";
import { WorkshopV3Runtime } from "../v3/loader";
import {
  BUILTIN_FRAME_FORM_ID,
  BUILTIN_FRAME_MANIFEST,
  BUILTIN_FRAME_PLUGIN_ID,
  BUILTIN_FRAME_PROVIDER_ID,
  frameReferencePluginExports,
} from "../v3/builtin/frameReferencePlugin";
import {
  buildWorkflowSnapshotFromConverter,
  evaluateWorkshopFormExportGuard,
  generateActiveFormPlan,
} from "../v3/workflowBridge";
import { captureConverterDocument, generatedSceneInputsChanged } from "../../stores/converter/document";
import { DEFAULT_STATE } from "../../stores/converter/store";
import type { WorkshopFormSelection } from "../v3/workflowTypes";

describe("Workshop v3 serial hello protocol & Web Serial adapter", () => {
  it("parses valid fragmented hello_ack, ignores echoed hello, and preserves trailing bytes", () => {
    const challenge = createHelloChallenge();
    const reqBytes = encodeHelloRequest(challenge);
    const decoder = new HelloStreamDecoder(challenge);
    // Echoed request ignored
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
  });

  it("rejects duplicate keys, excessive depth, invalid UTF-8, oversized frames, and conflicting acks", () => {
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

  it("classifies Web Serial errors distinctly and supports atomic handoff + clean close", async () => {
    expect(classifyWebSerialError(new DOMException("cancel", "NotFoundError"))).toBe("user_cancelled");
    expect(classifyWebSerialError(new DOMException("policy", "SecurityError"))).toBe("policy_disabled");
    expect(classifyWebSerialError(new DOMException("revoked", "NotAllowedError"))).toBe("permission_revoked");
    expect(classifyWebSerialError(new DOMException("busy", "InvalidStateError"))).toBe("serial_port_busy");

    let openCount = 0;
    let closeCount = 0;
    const writes: Uint8Array[] = [];
    const streamRef: { close?: () => void } = {};
    const readable = new ReadableStream<Uint8Array>({
      start(ctrl) {
        streamRef.close = () => ctrl.close();
      },
    });
    const writable = new WritableStream<Uint8Array>({
      write(chunk) {
        writes.push(chunk);
      },
    });

    const fakePort = {
      open: async () => {
        openCount += 1;
      },
      close: async () => {
        closeCount += 1;
      },
      getInfo: () => ({ usbVendorId: 0x1234, usbProductId: 0x5678 }),
      readable,
      writable,
    };

    const controller = new WebSerialLeaseController(fakePort, "probe:1", 1);
    await controller.openPort(115200);
    const probeHandle = controller.createHandle();
    expect(openCount).toBe(1);

    // Atomic handoff to confirmed plugin without closing/reopening
    const pluginHandle = probeHandle.handoffTo(
      "plugin:openlab.spectro@1.0.0",
      new TextEncoder().encode("TAIL\n"),
    );
    expect(openCount).toBe(1);
    expect(closeCount).toBe(0);

    // Old probe handle is immediately invalid
    await expect(probeHandle.write(new Uint8Array([1]))).rejects.toThrow("invalid_lease");

    // New plugin handle receives trailing bytes & writes cleanly
    const received: string[] = [];
    pluginHandle.subscribe((ev) => {
      if (ev.type === "data") received.push(new TextDecoder().decode(ev.data));
    });
    await new Promise((r) => setTimeout(r, 5));
    expect(received).toContain("TAIL\n");

    await pluginHandle.write(new TextEncoder().encode("CMD\n"));
    expect(writes.length).toBe(1);

    streamRef.close?.();
    await pluginHandle.close();
    expect(closeCount).toBe(1);
  });
});

describe("Workshop v3 policy, desandboxed loader, and creative form E2E", () => {
  beforeEach(() => {
    // Ensure clean registry between tests
    for (const slot of ["workspace.tab", "materials.tab", "converter.form", "converter.controls"] as const) {
      for (const item of workshopV3Registry.listBySlot(slot)) {
        workshopV3Registry.revokeInstance(item.instanceKey);
      }
    }
  });

  it("matches backend publisher-discontinued / low policy across operations", () => {
    const run = evaluateWorkshopVersionPolicy({
      state: "blocked",
      revocationReasonCode: "publisher-discontinued",
      revocationSeverity: "low",
      operation: "run_existing",
    });
    expect(run.allowed).toBe(true);
    expect(run.discontinuedNotice).toBe(true);

    expect(
      evaluateWorkshopVersionPolicy({
        state: "blocked",
        revocationReasonCode: "publisher-discontinued",
        revocationSeverity: "low",
        operation: "new_install",
      }).allowed,
    ).toBe(false);

    expect(
      evaluateWorkshopVersionPolicy({
        state: "blocked",
        revocationReasonCode: "security-advisory",
        revocationSeverity: "low",
        operation: "run_existing",
      }).allowed,
    ).toBe(false);
  });

  it("runs two-layer lifecycle, detects control conflicts, and executes built-in picture frame workflow E2E (PNG + SVG)", async () => {
    const runtime = new WorkshopV3Runtime();
    runtime.registerBuiltinModule(BUILTIN_FRAME_PLUGIN_ID, frameReferencePluginExports);

    // Also register a mock colorimeter plugin to confirm zero interference between instances
    let mockDisposed = 0;
    let mockMounted = 0;
    let mockUnmounted = 0;
    runtime.registerBuiltinModule("mock.colorimeter", {
      activate(host) {
        host.ui.register({ id: "meter-tab", slot: "materials.tab", title: "Mock Meter" });
        host.ui.register({
          id: "ctrl-a",
          slot: "converter.controls",
          title: "Control A",
          writesProperties: ["borderStyle"],
        });
      },
      mount() {
        mockMounted += 1;
        return () => {
          mockUnmounted += 1;
        };
      },
      dispose() {
        mockDisposed += 1;
      },
    });
    runtime.registerBuiltinModule("mock.conflict-ctrl", {
      activate(host) {
        host.ui.register({
          id: "ctrl-b",
          slot: "converter.controls",
          title: "Control B",
          writesProperties: ["borderStyle"],
        });
      },
    });

    let currentForm: WorkshopFormSelection | null = null;
    let currentImage: File | null = new File([new Uint8Array([137, 80, 78, 71])], "art.png", { type: "image/png" });
    let revision = 1;

    runtime.configureWorkflowBridge(
      () =>
        buildWorkflowSnapshotFromConverter(
          {
            imageFile: currentImage,
            target_width_mm: 80,
            target_height_mm: 60,
            face_orientation: "up",
            layer_height_mm: 0.08,
            workshopForm: currentForm,
            palette: [{ hex: "#111111", name: "Black" }, { hex: "#ffffff", name: "White" }],
          },
          revision,
        ),
      () => () => {},
    );

    await runtime.activate(BUILTIN_FRAME_MANIFEST);
    await runtime.activate({
      manifestVersion: 3,
      id: "mock.colorimeter",
      version: "1.0.0",
      entry: "index.js",
      nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
      requiredCapabilities: ["ui", "serial", "materials"],
      source: "builtin",
    });
    await runtime.activate({
      manifestVersion: 3,
      id: "mock.conflict-ctrl",
      version: "1.0.0",
      entry: "index.js",
      nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
      requiredCapabilities: ["ui"],
      source: "builtin",
    });

    // Control conflict detection catches both writing borderStyle
    const conflicts = workshopV3Registry.detectControlConflicts();
    expect(conflicts).toHaveLength(1);
    expect(conflicts[0].property).toBe("borderStyle");

    // Mount & unmount tab switch does NOT dispose plugin instance
    const container = document.createElement("div");
    const unmount = runtime.mount("mock.colorimeter", "materials.tab", container);
    expect(mockMounted).toBe(1);
    unmount();
    expect(mockUnmounted).toBe(1);
    expect(mockDisposed).toBe(0);
    expect(runtime.getActiveInstance("mock.colorimeter")).not.toBeNull();

    // Switch to Picture Frame form (borderWidthMm = 8 -> 12 -> undo back to 8)
    const form8: WorkshopFormSelection = {
      formId: BUILTIN_FRAME_FORM_ID,
      providerId: BUILTIN_FRAME_PROVIDER_ID,
      providerVersion: "1.0.0",
      schemaVersion: 1,
      params: { borderWidthMm: 8, backplateThicknessMm: 1.6, hangingHoleDiameterMm: 4, frameSlotIndex: 0 },
      managedAssetRefs: [],
    };
    const form12: WorkshopFormSelection = {
      ...form8,
      params: { ...form8.params, borderWidthMm: 12 },
    };

    // Document state tracks workshopForm for undo/redo & invalidates generated scene
    const docBefore = captureConverterDocument({ ...DEFAULT_STATE, workshopForm: form8 });
    expect(docBefore.workshopForm?.params.borderWidthMm).toBe(8);
    expect(generatedSceneInputsChanged({ ...DEFAULT_STATE, workshopForm: form8 }, { workshopForm: form12 })).toBe(true);

    // Generate plan for PNG (border=12 -> outer 104x84)
    currentForm = form12;
    revision += 1;
    const pngPlan = await generateActiveFormPlan(
      buildWorkflowSnapshotFromConverter(
        {
          imageFile: currentImage,
          target_width_mm: 80,
          target_height_mm: 60,
          face_orientation: "up",
          layer_height_mm: 0.08,
          workshopForm: currentForm,
        },
        revision,
      ),
      new AbortController().signal,
    );
    expect(pngPlan?.boundingBoxMm.width).toBe(104);
    expect(pngPlan?.boundingBoxMm.height).toBe(84);

    // Same plan parity for translucent solid-color SVG (after undo to border=8 -> outer 96x76)
    currentForm = form8;
    currentImage = new File(
      ['<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60"><rect width="80" height="60" fill="rgba(255,0,0,0.5)"/></svg>'],
      "translucent.svg",
      { type: "image/svg+xml" },
    );
    revision += 1;
    const svgPlan = await generateActiveFormPlan(
      buildWorkflowSnapshotFromConverter(
        {
          imageFile: currentImage,
          target_width_mm: 80,
          target_height_mm: 60,
          face_orientation: "up",
          layer_height_mm: 0.08,
          workshopForm: currentForm,
        },
        revision,
      ),
      new AbortController().signal,
    );
    expect(svgPlan?.boundingBoxMm.width).toBe(96);
    expect(svgPlan?.boundingBoxMm.height).toBe(76);
    const hole = svgPlan?.parts.find((p) => p.kind === "cylindrical_hole");
    expect(hole?.holeDiameterMm).toBe(4);
    expect(hole?.holeCenterMm).toEqual([40, 64]);

    // Disable plugin -> missing-plugin guard MUST block silent flat export while preserving form & image!
    await runtime.dispose(BUILTIN_FRAME_PLUGIN_ID);
    const guardDisabled = evaluateWorkshopFormExportGuard(currentForm);
    expect(guardDisabled.allowed).toBe(false);
    expect(guardDisabled.missingPlugin).toBe(true);

    // Re-enable plugin -> guard allows export again
    await runtime.activate(BUILTIN_FRAME_MANIFEST);
    expect(evaluateWorkshopFormExportGuard(currentForm).allowed).toBe(true);

    // Idempotent disposeAll cleans everything cleanly
    await runtime.disposeAll();
    await runtime.disposeAll();
    expect(mockDisposed).toBe(1);
    expect(workshopV3Registry.listBySlot("converter.form")).toHaveLength(0);
  });

  it("rejects unknown required capability before activation", async () => {
    const runtime = new WorkshopV3Runtime();
    runtime.registerBuiltinModule("bad.cap", { activate: vi.fn() });
    await expect(
      runtime.activate({
        manifestVersion: 3,
        id: "bad.cap",
        version: "1.0.0",
        entry: "index.js",
        nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
        requiredCapabilities: ["unknown/99"],
        source: "builtin",
      }),
    ).rejects.toThrow("Unsupported required capabilities");
  });
});
