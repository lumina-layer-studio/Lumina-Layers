import { afterEach, describe, expect, it, vi } from "vitest";

import apiClient from "../api/client";
import { importGradientCardMaterials } from "../api/extractor";
import type { GradientCardMaterialBulkImportResponse } from "../api/types";
import {
  WORKSHOP_PERMISSION_NAMES,
  isWorkshopRpcMethod,
} from "../workshop/contracts";
import {
  createSyntheticWorkshopHandlers,
  createWorkshopMaterialImportHandler,
  type WorkshopMaterialImportConfirmation,
  type WorkshopMaterialImportServices,
} from "../workshop/runtime/handlers";
import { WORKSHOP_MATERIAL_IMPORT_MAX_BYTES } from "../workshop/runtime/payloadValidation";
import {
  createWorkshopRpcHost,
  type WorkshopMessagePort,
  type WorkshopRpcHost,
} from "../workshop/runtime/rpcHost";

const identity = { moduleId: "example.calibration", moduleVersion: "1.0.0" };
const hosts: WorkshopRpcHost[] = [];

afterEach(() => {
  hosts.splice(0).forEach((host) => host.close());
  vi.restoreAllMocks();
});

function control(action: string, requestId = "import-1") {
  return {
    protocol: "lumina-workshop-rpc",
    version: 1,
    kind: "control",
    requestId,
    action,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((finish) => { resolve = finish; });
  return { promise, resolve };
}

function request(payload: unknown, requestId = "import-1") {
  return {
    protocol: "lumina-workshop-rpc",
    version: 1,
    kind: "request",
    requestId,
    method: "material.import",
    payload,
  };
}

function archive(bytes = 16): ArrayBuffer {
  return new Uint8Array(bytes).fill(7).buffer;
}

function importResponse(): GradientCardMaterialBulkImportResponse {
  return {
    status: "success",
    message: "Imported 1 material",
    imported_count: 1,
    imported_materials: [
      { material_name: "PLA White", directory_name: "example-pla-white" },
    ],
  };
}

function httpError(status: number, detail: unknown = "detail") {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    response: { status, data: { detail } },
  });
}

function setup(
  overrides: Partial<WorkshopMaterialImportServices> = {},
  permissions: string[] = ["material.import"],
  autoCommit = true,
) {
  const prompts: Array<{
    request: WorkshopMaterialImportConfirmation;
    signal: AbortSignal;
    answer(confirmed: boolean): void;
  }> = [];
  const services = {
    confirm: vi.fn(
      (request: WorkshopMaterialImportConfirmation, signal: AbortSignal) =>
        new Promise<boolean>((resolve) => {
          signal.addEventListener("abort", () => resolve(false));
          prompts.push({ request, signal, answer: resolve });
        }),
    ),
    importArchive: vi.fn().mockResolvedValue(importResponse()),
    refreshLibrary: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
  const timers = new Set<() => void>();
  const messages: unknown[] = [];
  const port: WorkshopMessagePort = {
    onmessage: null,
    onmessageerror: null,
    start() {},
    close() { messages.push({ kind: "port-closed" }); },
    postMessage(message) {
      messages.push(message);
      const value = message as Record<string, unknown>;
      if (autoCommit && value.action === "material-import-prepared") {
        queueMicrotask(() => {
          port.onmessage?.({
            data: control("material-import-commit", value.requestId as string),
          } as MessageEvent);
        });
      }
    },
  };
  const host = createWorkshopRpcHost({
    identity,
    permissions: new Set(permissions),
    handlers: {
      "material.import": createWorkshopMaterialImportHandler(services),
    },
    scheduler: {
      set(callback) { timers.add(callback); return callback; },
      clear(handle) { timers.delete(handle as () => void); },
    },
  });
  host.attach(port);
  hosts.push(host);
  const nextPrompt = async () => {
    await vi.waitFor(() => expect(prompts.length).toBeGreaterThan(0));
    return prompts.shift()!;
  };
  return {
    host,
    services,
    nextPrompt,
    messages,
    receive(data: unknown) { port.onmessage?.({ data } as MessageEvent); },
    expireRequests() { [...timers].forEach((expire) => expire()); },
  };
}

describe("Workshop material.import contract", () => {
  it("appends the permission and method to the host-side contract", () => {
    expect(WORKSHOP_PERMISSION_NAMES).toEqual([
      "image.pick",
      "project.storage",
      "color-library.read",
      "handoff.image",
      "material.import",
      "stack-result.read",
      "swatch-card.export",
    ]);
    expect(isWorkshopRpcMethod("material.import")).toBe(true);
    expect(isWorkshopRpcMethod("stackResult.read")).toBe(true);
    expect(isWorkshopRpcMethod("swatchCard.generate")).toBe(true);
    expect(isWorkshopRpcMethod("swatchCard.download")).toBe(true);
  });

  it("denies a module that did not declare material.import", async () => {
    const { host, services } = setup({}, ["color-library.read"]);
    const response = await host.dispatch(
      request({ archiveBytes: archive(), fileName: "material.zip" }),
    );
    expect(response).toMatchObject({
      ok: false,
      error: { code: "permission-denied" },
    });
    expect(services.confirm).not.toHaveBeenCalled();
  });

  it.each([
    [
      "oversized archive",
      { archiveBytes: archive(WORKSHOP_MATERIAL_IMPORT_MAX_BYTES + 1), fileName: "big.zip" },
      "rpc-binary-too-large",
    ],
    ["empty archive", { archiveBytes: new ArrayBuffer(0), fileName: "a.zip" }, "rpc-payload-invalid"],
    ["typed array instead of buffer", { archiveBytes: new Uint8Array(4), fileName: "a.zip" }, "rpc-payload-invalid"],
    ["name without .zip", { archiveBytes: archive(), fileName: "material.json" }, "rpc-payload-invalid"],
    ["path in name", { archiveBytes: archive(), fileName: "../material.zip" }, "rpc-payload-invalid"],
    ["unknown key", { archiveBytes: archive(), fileName: "a.zip", directory: "x" }, "rpc-payload-invalid"],
    [
      "too many summary materials",
      {
        archiveBytes: archive(),
        fileName: "a.zip",
        summary: { materials: Array.from({ length: 17 }, (_, i) => ({ name: `M${i}` })) },
      },
      "rpc-payload-invalid",
    ],
    [
      "long summary string",
      { archiveBytes: archive(), fileName: "a.zip", summary: { materials: [{ name: "x".repeat(121) }] } },
      "rpc-payload-invalid",
    ],
    [
      "multi-line summary text",
      { archiveBytes: archive(), fileName: "a.zip", summary: { materials: [{ name: "PLA\nWhite" }] } },
      "rpc-payload-invalid",
    ],
    [
      "too many notes",
      {
        archiveBytes: archive(),
        fileName: "a.zip",
        summary: { materials: [{ name: "PLA", notes: Array.from({ length: 9 }, () => "n") }] },
      },
      "rpc-payload-invalid",
    ],
    [
      "unknown summary field",
      { archiveBytes: archive(), fileName: "a.zip", summary: { materials: [{ name: "PLA", rgb: [1, 2, 3] }] } },
      "rpc-payload-invalid",
    ],
  ])("rejects a %s before any dialog", async (_label, payload, code) => {
    const { host, services } = setup();
    const response = await host.dispatch(request(payload));
    expect(response).toMatchObject({ ok: false, error: { code } });
    expect(services.confirm).not.toHaveBeenCalled();
    expect(services.importArchive).not.toHaveBeenCalled();
  });

  it("returns cancelled without contacting the server when the user declines", async () => {
    const { host, services, nextPrompt } = setup();
    const pending = host.dispatch(
      request({ archiveBytes: archive(), fileName: "material.zip" }),
    );
    (await nextPrompt()).answer(false);
    expect(await pending).toMatchObject({
      ok: true,
      result: { status: "cancelled" },
    });
    expect(services.importArchive).not.toHaveBeenCalled();
    expect(services.refreshLibrary).not.toHaveBeenCalled();
  });

  it("imports once after confirmation, refreshes the library, and maps the result", async () => {
    const { host, services, nextPrompt } = setup();
    const summary = {
      materials: [{ name: "PLA White", brand: "Example", notes: ["3 readings"] }],
    };
    const pending = host.dispatch(
      request({ archiveBytes: archive(32), fileName: "pla-white.zip", summary }),
    );
    const prompt = await nextPrompt();
    expect(prompt.request).toEqual({
      identity,
      fileName: "pla-white.zip",
      sizeBytes: 32,
      summary,
    });
    prompt.answer(true);
    expect(await pending).toMatchObject({
      ok: true,
      result: {
        status: "imported",
        materials: [{ directoryName: "example-pla-white", name: "PLA White" }],
      },
    });
    expect(services.importArchive).toHaveBeenCalledTimes(1);
    const file = vi.mocked(services.importArchive).mock.calls[0][0];
    expect(file.name).toBe("pla-white.zip");
    expect(file.size).toBe(32);
    expect(services.refreshLibrary).toHaveBeenCalledTimes(1);
  });

  it("still reports success when only the library refresh fails", async () => {
    const { host, nextPrompt } = setup({
      refreshLibrary: vi.fn().mockRejectedValue(new Error("offline")),
    });
    const pending = host.dispatch(
      request({ archiveBytes: archive(), fileName: "material.zip" }),
    );
    (await nextPrompt()).answer(true);
    expect(await pending).toMatchObject({ ok: true, result: { status: "imported" } });
  });

  it.each([
    [httpError(422, "Material archive is missing material.json"), "material-import-invalid", "Material archive is missing material.json", false],
    [httpError(422, "Bad file /tmp/upload-123/archive.zip"), "material-import-invalid", "The material archive is invalid.", false],
    [httpError(422, [{ msg: "field required" }]), "material-import-invalid", "The material archive is invalid.", false],
    [httpError(403), "material-import-unavailable", "Material import is only available on a local or desktop host.", false],
    [httpError(500), "material-import-failed", "The host could not confirm the material import outcome. Check the material library before trying again.", false],
    [new Error("Network Error"), "material-import-failed", "The host could not confirm the material import outcome. Check the material library before trying again.", false],
  ])("maps import failure %# to a stable code", async (error, code, message, retryable) => {
    const { host, services, nextPrompt } = setup({
      importArchive: vi.fn().mockRejectedValue(error),
    });
    const pending = host.dispatch(
      request({ archiveBytes: archive(), fileName: "material.zip" }),
    );
    (await nextPrompt()).answer(true);
    expect(await pending).toEqual({
      protocol: "lumina-workshop-rpc",
      version: 1,
      kind: "response",
      requestId: "import-1",
      ok: false,
      error: { code, message, retryable },
    });
    expect(services.refreshLibrary).not.toHaveBeenCalled();
  });

  it("allows one pending import per module", async () => {
    const { host, nextPrompt } = setup();
    const first = host.dispatch(
      request({ archiveBytes: archive(), fileName: "first.zip" }, "first"),
    );
    const prompt = await nextPrompt();
    expect(
      await host.dispatch(
        request({ archiveBytes: archive(), fileName: "second.zip" }, "second"),
      ),
    ).toMatchObject({
      ok: false,
      error: { code: "material-import-busy", retryable: true },
    });
    prompt.answer(false);
    expect(await first).toMatchObject({ ok: true, result: { status: "cancelled" } });

    const third = host.dispatch(
      request({ archiveBytes: archive(), fileName: "third.zip" }, "third"),
    );
    (await nextPrompt()).answer(false);
    expect(await third).toMatchObject({ ok: true, result: { status: "cancelled" } });
  });

  it("dismisses the dialog when the frame closes", async () => {
    const { host, services, nextPrompt } = setup();
    const pending = host.dispatch(
      request({ archiveBytes: archive(), fileName: "material.zip" }),
    );
    const prompt = await nextPrompt();
    host.close();
    expect(prompt.signal.aborted).toBe(true);
    expect(await pending).toMatchObject({ ok: false, error: { code: "rpc-host-closed" } });
    await Promise.resolve();
    expect(services.importArchive).not.toHaveBeenCalled();
  });

  it("waits for a matching commit after the host confirmation", async () => {
    const { host, services, nextPrompt, receive, messages } = setup({}, undefined, false);
    const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }));
    const prompt = await nextPrompt();
    receive(control("material-import-commit"));
    prompt.answer(true);
    await vi.waitFor(() => expect(messages).toContainEqual(control("material-import-prepared")));
    expect(services.importArchive).not.toHaveBeenCalled();

    for (const invalid of [
      control("material-import-commit", "other-request"),
      { ...control("material-import-commit"), version: 2 },
      { ...control("material-import-commit"), protocol: "other-protocol" },
      { ...control("material-import-commit"), extra: true },
      Object.assign([], control("material-import-commit")),
      control("material-import-prepared"),
    ]) receive(invalid);
    await Promise.resolve();
    expect(services.importArchive).not.toHaveBeenCalled();

    receive(control("material-import-commit"));
    receive(control("material-import-commit"));
    expect(await pending).toMatchObject({ ok: true, result: { status: "imported" } });
    expect(services.importArchive).toHaveBeenCalledTimes(1);
  });

  it.each(["before-confirmation", "after-prepared"])(
    "cancels %s without accepting a later commit",
    async (phase) => {
      const { host, services, nextPrompt, receive, messages } = setup({}, undefined, false);
      const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }));
      const prompt = await nextPrompt();
      if (phase === "after-prepared") {
        prompt.answer(true);
        await vi.waitFor(() => expect(messages).toContainEqual(control("material-import-prepared")));
      }
      receive(control("material-import-cancel"));
      expect(prompt.signal.aborted).toBe(true);
      expect(await pending).toMatchObject({ ok: true, result: { status: "cancelled" } });
      prompt.answer(true);
      receive(control("material-import-commit"));
      await Promise.resolve();
      expect(services.importArchive).not.toHaveBeenCalled();
    },
  );

  it("expires an uncommitted request and refuses its late commit", async () => {
    const { host, services, nextPrompt, receive, messages, expireRequests } = setup({}, undefined, false);
    const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }));
    (await nextPrompt()).answer(true);
    await vi.waitFor(() => expect(messages).toContainEqual(control("material-import-prepared")));
    expireRequests();
    receive(control("material-import-commit"));
    expect(await pending).toMatchObject({ ok: false, error: { code: "rpc-timeout", retryable: true } });
    expect(services.importArchive).not.toHaveBeenCalled();
  });

  it("does not apply the confirmation deadline after upload starts", async () => {
    const upload = deferred<GradientCardMaterialBulkImportResponse>();
    const { host, services, nextPrompt, expireRequests } = setup({
      importArchive: vi.fn().mockReturnValue(upload.promise),
    });
    const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }));
    (await nextPrompt()).answer(true);
    await vi.waitFor(() => expect(services.importArchive).toHaveBeenCalledTimes(1));
    expireRequests();
    upload.resolve(importResponse());
    expect(await pending).toMatchObject({ ok: true, result: { status: "imported" } });
  });

  it.each(["cancel", "close"])(
    "aborts an in-flight upload on %s without promising it was not imported",
    async (action) => {
      const upload = deferred<GradientCardMaterialBulkImportResponse>();
      let uploadSignal: AbortSignal | undefined;
      const { host, services, nextPrompt, receive } = setup({
        importArchive: vi.fn((_file: File, signal: AbortSignal) => {
          uploadSignal = signal;
          return upload.promise;
        }),
      });
      const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }));
      (await nextPrompt()).answer(true);
      await vi.waitFor(() => expect(services.importArchive).toHaveBeenCalledTimes(1));
      if (action === "cancel") receive(control("material-import-cancel"));
      else host.close();
      expect(uploadSignal?.aborted).toBe(true);
      expect(await pending).toMatchObject({
        ok: false,
        error: { code: "material-import-outcome-unknown", retryable: false },
      });
      // Simulate a server commit that completed despite the HTTP abort.
      upload.resolve(importResponse());
    },
  );

  it("reports the committed import without waiting for the library refresh", async () => {
    const refresh = deferred<void>();
    const { host, services, nextPrompt } = setup({
      refreshLibrary: vi.fn().mockReturnValue(refresh.promise),
    });
    let response: unknown;
    const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }))
      .then((value) => { response = value; });
    (await nextPrompt()).answer(true);
    try {
      await vi.waitFor(() => expect(services.refreshLibrary).toHaveBeenCalledTimes(1));
      await vi.waitFor(() => expect(response).toMatchObject({ ok: true, result: { status: "imported" } }));
    } finally {
      refresh.resolve();
      await pending;
    }
  });

  it("sends the committed request's terminal outcome before closing the port", async () => {
    const upload = deferred<GradientCardMaterialBulkImportResponse>();
    const { host, services, nextPrompt, messages } = setup({
      importArchive: vi.fn().mockReturnValue(upload.promise),
    });
    const pending = host.dispatch(request({ archiveBytes: archive(), fileName: "material.zip" }));
    (await nextPrompt()).answer(true);
    await vi.waitFor(() => expect(services.importArchive).toHaveBeenCalledTimes(1));
    host.close();
    expect(messages.slice(-2)).toMatchObject([
      { kind: "response", requestId: "import-1", ok: false,
        error: { code: "material-import-outcome-unknown", retryable: false } },
      { kind: "port-closed" },
    ]);
    await pending;
    upload.resolve(importResponse());
  });

  it("passes the upload signal to the shared HTTP client", async () => {
    const controller = new AbortController();
    const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: importResponse() });
    const file = new File([archive()], "material.zip", { type: "application/zip" });
    await importGradientCardMaterials([file], { signal: controller.signal });
    expect(post).toHaveBeenCalledWith(
      "/extractor/gradient-card-materials/import",
      expect.any(FormData),
      expect.objectContaining({ signal: controller.signal }),
    );
  });

  it("returns a fixture result from synthetic handlers without touching the library", async () => {
    const handler = createSyntheticWorkshopHandlers()["material.import"];
    expect(handler).toBeDefined();
    expect(
      await handler!(
        { archiveBytes: archive(), fileName: "material.zip" },
        { identity, signal: new AbortController().signal },
      ),
    ).toEqual({
      status: "imported",
      materials: [{ directoryName: "fixture-material", name: "Fixture material" }],
    });
  });
});
