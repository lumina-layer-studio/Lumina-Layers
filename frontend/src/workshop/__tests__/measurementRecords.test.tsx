import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../../App";
import apiClient from "../../api/client";
import MeasurementRecordsPanel from "../../components/materialWorkbench/MeasurementRecordsPanel";
import { useWidgetStore } from "../../stores/widgetStore";
import { WebSerialLeaseController } from "../serial/webSerialAdapter";
import { workshopV3Runtime as runtime, type V3PluginManifest } from "../v3/loader";
import { offerMeasurement } from "../v3/measurementJobs";

function validCatalogFor(m: V3PluginManifest, overrides: {
  installed?: Record<string, unknown>;
  version?: Record<string, unknown>;
  verified?: boolean;
} = {}) {
  return {
    verified: overrides.verified ?? true,
    installed: {
      [m.id]: {
        module_id: m.id, source: m.source, version: m.version, entry: m.entry,
        enabled: true, intact: true, package_sha256: "pkg", manifest_sha256: "man",
        ...(overrides.installed ?? {}),
      },
    },
    index: {
      modules: [{
        moduleId: m.id,
        versions: [{
          version: m.version, sha256: "pkg", manifestSha256: "man",
          requiredCapabilities: m.requiredCapabilities, state: "active",
          ...(overrides.version ?? {}),
        }],
      }],
    },
  };
}

const meter: V3PluginManifest = {
  manifestVersion: 3, id: "lab.meter", version: "1.0.0", entry: "meter.mjs",
  nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
  requiredCapabilities: ["serial", "ui", "materials"], source: "registry",
};
const pair = { white: { id: "white-1", revision: "r1" }, black: { id: "black-1", revision: "r2" } };
const optics = { channel_kind: "bands", geometry: "45/0", illuminant: "D65", observer: "2°" };
const anchor = { thickness_mm: 3, optics, reflectance_ratio: [0.3, 1.35], backing_ref: pair, draft: false };
const payload = {
  source_scope: meter.id, op_id: "op-1", captured_at: "2026-12-20T01:02:03Z", optics,
  observations: [{ reflectance_ratio: [1.35, 0.1] }],
};
const sample = {
  ...payload, measured_lab: [56, -3, 10], backing_ref: pair,
  layers: [
    { material_id: "PLA", revision_id: "red", thickness_mm: 0.12 },
    { material_id: "PETG", revision_id: "clear", thickness_mm: 0.08 },
  ],
};
const base = "/workshop/v1/v3/";
const replies: Record<string, unknown> = {
  backings: { backings: [
    { ...anchor, side: "white", ...pair.white },
    { ...anchor, side: "black", ...pair.black },
    { ...anchor, side: "black", id: "draft", revision: "r3", draft: true, backing_ref: null },
  ] },
  "measurements/inbox": { records: [
    { receipt: { record_id: "a", target: "inbox" }, payload },
    { receipt: { record_id: "b", target: "raw_archived" }, payload: { ...payload, source_scope: "other.meter" } },
  ] },
  "measurements/conflicts": { records: [
    { receipt: { status: "conflict", conflict_id: "conflict-42", payload_hash: "hash" }, payload },
    { conflict_id: "import-43", backing_snapshot: pair },
  ] },
  "recipe-validations": { records: [
    { receipt: { record_id: "sample" }, payload: { ...sample, op_id: "pending", substrate: "paper" } },
    { receipt: { record_id: "sample2" }, payload: { ...sample, prediction: {
      model_version: "model-v3", predicted_lab: [56, -3, 9], delta_e_method: "76", delta_e: 1,
    } } },
  ] },
};

function mockReads() {
  return vi.spyOn(apiClient, "get").mockImplementation(async url => ({
    data: url.startsWith(base) ? replies[url.slice(base.length)] : { status: "ok" },
  }));
}

afterEach(async () => {
  cleanup();
  await runtime.dispose(meter.id);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("reads every local collection without a plugin and keeps validations out of fitting", async () => {
  const get = mockReads();
  const post = vi.spyOn(apiClient, "post");
  const catalog = vi.fn(async () => Response.json({ installed: {} }));
  vi.stubGlobal("fetch", catalog);
  render(<MeasurementRecordsPanel />);
  expect(await screen.findByText("单侧草稿")).toBeVisible();
  expect(screen.getAllByText("已配对")).toHaveLength(2);
  expect(screen.getAllByText(/3 mm 裸板锚点/)).toHaveLength(3);
  expect(screen.getAllByText(/45\/0.*0.3–1.35/)).toHaveLength(3);
  expect(screen.getByText("未归槽")).toBeVisible();
  expect(screen.getByText("原始数据已归档")).toBeVisible();
  expect(screen.getByText(/other.meter/)).toBeVisible();
  expect(screen.getByText(/conflict-42/).closest("li")).toHaveTextContent("lab.meter · op-1");
  expect(screen.getByText(/import-43/)).toBeVisible();
  const pending = screen.getByText(/待计算/).closest("li")!;
  expect(pending).toHaveTextContent("PLA @ red · 0.12 mm");
  expect(pending).toHaveTextContent("PETG @ clear · 0.08 mm");
  expect(pending).toHaveTextContent("paper");
  expect(pending).toHaveTextContent("56, -3, 10");
  expect(pending).toHaveTextContent("D65 / 2°");
  expect(within(pending).queryByText(/ΔE/)).toBeNull();
  expect(screen.getByText(/ΔE 1/).closest("li")).toHaveTextContent("56, -3, 9");
  expect(screen.getByText(/model-v3/)).toBeVisible();
  expect(get.mock.calls.map(([url]) => url)).toEqual(Object.keys(replies).map(path => base + path));
  expect(catalog).not.toHaveBeenCalled();
  for (const name of ["新建一对黑白背板", "复测白背板", "复测黑背板"]) {
    fireEvent.click(screen.getByRole("button", { name }));
    await waitFor(() => expect(screen.getAllByText(/创意工坊安装或启用测色插件/)).toHaveLength(catalog.mock.calls.length));
  }
  expect(catalog).toHaveBeenCalledTimes(3);
  expect(post).not.toHaveBeenCalled();
});

it("isolates failed collection reads and retries from the toolbar", async () => {
  mockReads().mockRejectedValueOnce(Error("offline"));
  render(<MeasurementRecordsPanel />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取本地记录");
  expect(screen.getByText(/conflict-42/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(await screen.findByText("单侧草稿")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("mounts a registered materials tab from the app and only unmounts the view on navigation", async () => {
  mockReads();
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(validCatalogFor(meter))));
  useWidgetStore.setState({ activeTab: "material-measurements" });
  render(<App />);
  await screen.findByText("单侧草稿", {}, { timeout: 5000 });
  const unmount = vi.fn();
  const dispose = vi.fn();
  const onJobOffer = vi.fn();
  const activate = vi.fn(async () => {});
  const port = { open: vi.fn(), close: vi.fn(), readable: null, writable: null };
  const key = await act(() => runtime.activate(meter, { moduleLoader: async () => ({
    activate(host) {
      host.ui.register({ id: "capture", slot: "materials.tab", title: "Reader", titleByLocale: { zh: "测色仪", en: "Reader" } });
      return activate();
    },
    mount(slot, el) {
      el.textContent = slot;
      return unmount;
    },
    onJobOffer, dispose,
  }) }));
  const controller = new WebSerialLeaseController(port, key, 1);
  await controller.openPort();
  const lease = controller.createHandle();
  await runtime.attachSerialLease(meter.id, lease);
  const tab = screen.getByRole("tab", { name: "测色仪" });
  fireEvent.click(tab);
  expect(await screen.findByText("materials.tab")).toBeVisible();
  fireEvent.click(screen.getByTestId("subtab-material-measurements"));
  expect(unmount).toHaveBeenCalledOnce();
  expect(screen.queryByText("materials.tab")).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "复测黑背板" }));
  expect(await screen.findByText("materials.tab")).toBeVisible();
  expect(onJobOffer).toHaveBeenCalledWith({
    job_id: expect.any(String), kind: "backing_remeasure", side: "black", backing_ref: pair,
  });
  expect(runtime.getActiveInstance(meter.id)?.instanceKey).toBe(key);
  expect(activate).toHaveBeenCalledOnce();
  expect(dispose).not.toHaveBeenCalled();
  expect(port.open).toHaveBeenCalledOnce();
  expect(port.close).not.toHaveBeenCalled();
  expect(lease.isOpen).toBe(true);
  await act(() => runtime.dispose(meter.id));
  expect(await screen.findByText("单侧草稿")).toBeVisible();
  expect(screen.queryByRole("tab", { name: "测色仪" })).toBeNull();
});

it("activates an enabled installed meter on demand and reuses it for the next job", async () => {
  mockReads();
  const info = { version: meter.version, sha256: "package", manifestSha256: "manifest",
    requiredCapabilities: meter.requiredCapabilities, state: "active" };
  const catalog = {
    verified: true,
    installed: {
      [meter.id]: { module_id: meter.id, source: meter.source, version: meter.version, entry: meter.entry,
        enabled: false },
    },
    index: { modules: [{ moduleId: meter.id, versions: [info] }] },
  };
  const readCatalog = vi.fn(async () => Response.json(catalog));
  vi.stubGlobal("fetch", readCatalog);
  const activate = runtime.activate.bind(runtime);
  const onJobOffer = vi.fn();
  const start = vi.spyOn(runtime, "activate").mockImplementation((manifest, options) =>
    activate(manifest, { ...options, moduleLoader: async () => ({ activate() {}, onJobOffer }) }));
  render(<MeasurementRecordsPanel />);
  const create = await screen.findByRole("button", { name: "新建一对黑白背板" });
  expect(start).not.toHaveBeenCalled();
  fireEvent.click(create);
  expect(await screen.findByText(/创意工坊安装或启用测色插件/)).toBeVisible();
  expect(start).not.toHaveBeenCalled();
  catalog.installed[meter.id].enabled = true;
  fireEvent.click(create);
  await waitFor(() => expect(onJobOffer).toHaveBeenCalledWith({ kind: "backing_pair_create", job_id: expect.any(String) }));
  expect(runtime.getActiveInstance(meter.id)?.manifest.entry).toBe(meter.entry);
  fireEvent.click(screen.getByRole("button", { name: "复测白背板" }));
  await waitFor(() => expect(onJobOffer).toHaveBeenCalledTimes(2));
  expect(onJobOffer.mock.calls[1][0].job_id).not.toBe(onJobOffer.mock.calls[0][0].job_id);
  expect(start).toHaveBeenCalledOnce();
  expect(readCatalog).toHaveBeenCalledTimes(3);
});

it("re-verifies active plugins against live catalog, guards upgrade/dispose races, and preserves latest click order", async () => {
  // P1-1: local-dev plugin & revoked/disabled active registry plugin must never receive jobs.
  const localDev: V3PluginManifest = {
    manifestVersion: 3, id: "dev.meter", version: "0.1.0", entry: "dev.mjs",
    nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
    requiredCapabilities: ["materials"], source: "local-dev",
  };
  const devOffer = vi.fn();
  await runtime.activate(localDev, { moduleLoader: async () => ({ activate() {}, onJobOffer: devOffer }) });
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ verified: true, installed: {}, index: { modules: [] } })));
  await expect(offerMeasurement({ kind: "backing_pair_create" })).resolves.toEqual({ status: "no_plugin" });
  expect(devOffer).not.toHaveBeenCalled();
  await runtime.dispose(localDev.id);

  const regOffer = vi.fn();
  await runtime.activate(meter, { moduleLoader: async () => ({ activate() {}, onJobOffer: regOffer }) });
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(validCatalogFor(meter, {
    installed: { enabled: false },
    version: { state: "blocked", revocation: { severity: "high", reason: "security" } },
  }))));
  await expect(offerMeasurement({ kind: "backing_pair_create" })).resolves.toEqual({ status: "no_plugin" });
  expect(regOffer).not.toHaveBeenCalled();
  expect(runtime.getActiveInstance(meter.id)).toBeNull();

  // P1-1: delayed catalog + dispose during fetch must NOT reactivate the disposed module.
  let resolveSlowCatalog!: (r: Response) => void;
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(r => { resolveSlowCatalog = r; })));
  const slowStart = vi.spyOn(runtime, "activate");
  const pendingSlow = offerMeasurement({ kind: "backing_pair_create" });
  await runtime.dispose(meter.id);
  resolveSlowCatalog(Response.json(validCatalogFor(meter)));
  await expect(pendingSlow).resolves.toEqual({ status: "no_plugin" });
  expect(slowStart).not.toHaveBeenCalled();
  slowStart.mockRestore();

  // P1-2: blocking activate on click A followed by click B must deliver ONLY B (never A overwriting B).
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(validCatalogFor(meter))));
  let releaseActivate!: () => void;
  const received: string[] = [];
  const rawActivate = runtime.activate.bind(runtime);
  const actSpy = vi.spyOn(runtime, "activate").mockImplementation((manifest, options) =>
    rawActivate(manifest, {
      ...options,
      moduleLoader: async () => ({
        async activate() {
          await new Promise<void>(r => { releaseActivate = r; });
        },
        onJobOffer(offer) {
          if (offer) received.push(offer.kind);
        },
      }),
    }));
  const clickA = offerMeasurement({ kind: "backing_pair_create" });
  await waitFor(() => expect(releaseActivate).toBeTypeOf("function"));
  const clickB = offerMeasurement({ kind: "backing_remeasure", side: "black", backing_ref: pair });
  await Promise.resolve();
  releaseActivate();
  const [resA, resB] = await Promise.all([clickA, clickB]);
  expect(resA).toEqual({ status: "superseded" });
  expect(resB).toEqual({ status: "delivered", moduleId: meter.id });
  expect(received).toEqual(["backing_remeasure"]);
  expect(actSpy).toHaveBeenCalledOnce();
  actSpy.mockRestore();
});

it("registers desktop serial owner on cold start, awaits async onJobOffer errors, and aborts blocked activate on dispose", async () => {
  // P1-3: Electron desktop serial owner registration & cleanup on dispose.
  const registerPluginOwner = vi.fn(async ({ ownerInstanceId }: { ownerInstanceId: string }) => ({
    ok: true, ownerInstanceId: `bound:${ownerInstanceId}`,
  }));
  const revokePluginOwner = vi.fn(async () => ({ ok: true }));
  (window as unknown as Record<string, unknown>).electronAPI = {
    serial: { registerPluginOwner, revokePluginOwner },
  };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(validCatalogFor(meter))));
  let rejectNext = false;
  const rawActivate = runtime.activate.bind(runtime);
  const actSpy = vi.spyOn(runtime, "activate").mockImplementation((manifest, options) =>
    rawActivate(manifest, {
      ...options,
      moduleLoader: async () => ({
        activate() {},
        async onJobOffer() {
          if (rejectNext) throw new Error("plugin_rejected");
        },
      }),
    }));
  const delivered = await offerMeasurement({ kind: "backing_pair_create" });
  expect(delivered).toEqual({ status: "delivered", moduleId: meter.id });
  expect(registerPluginOwner).toHaveBeenCalledOnce();
  expect(runtime.hasDesktopSerialOwner(meter.id)).toBe(true);
  const firstOffer = runtime.getJobOffer(meter.id);

  // P2-1: async rejected onJobOffer propagates rejection and does NOT commit stale jobOffer state.
  rejectNext = true;
  await expect(
    runtime.dispatchJobOffer(meter.id, { job_id: "bad-async", kind: "backing_remeasure", side: "white", backing_ref: pair }),
  ).rejects.toThrow("plugin_rejected");
  expect(runtime.getJobOffer(meter.id)).toEqual(firstOffer);

  await runtime.dispose(meter.id);
  expect(revokePluginOwner).toHaveBeenCalledWith(expect.stringMatching(/^bound:/));
  delete (window as unknown as Record<string, unknown>).electronAPI;
  actSpy.mockRestore();

  // P2-2: activate awaiting AbortSignal unblocks cleanly when dispose() is called.
  let aborted = false;
  const blockedActivate = runtime.activate(meter, {
    moduleLoader: async () => ({
      activate(_host, signal) {
        return new Promise<void>((_res, rej) => {
          signal.addEventListener("abort", () => {
            aborted = true;
            rej(new Error("aborted"));
          });
        });
      },
    }),
  });
  await waitFor(() => expect(runtime.getActiveInstance(meter.id)).not.toBeNull());
  await runtime.dispose(meter.id);
  await expect(blockedActivate).rejects.toThrow("aborted");
  expect(aborted).toBe(true);
  expect(runtime.getActiveInstance(meter.id)).toBeNull();
});

it("handles 150k reflectance points without stack overflow and isolates malformed backing rows", async () => {
  const hugeValues = Array.from({ length: 150_000 }, (_, i) => (i === 0 ? 0.05 : i === 149_999 ? 1.35 : 0.5));
  const spy = vi.spyOn(apiClient, "get").mockImplementation(async url => {
    if (url === `${base}backings`) {
      return { data: { backings: [{ ...anchor, side: "white", ...pair.white, reflectance_ratio: hugeValues }] } };
    }
    return { data: url.startsWith(base) ? replies[url.slice(base.length)] : { status: "ok" } };
  });
  render(<MeasurementRecordsPanel />);
  expect(await screen.findByText(/0.05–1.35/)).toBeVisible();
  cleanup();

  spy.mockImplementation(async url => {
    if (url === `${base}backings`) return { data: { backings: [{}, {}] } };
    return { data: url.startsWith(base) ? replies[url.slice(base.length)] : { status: "ok" } };
  });
  render(<MeasurementRecordsPanel />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取本地记录");
  expect(screen.getByText(/conflict-42/)).toBeVisible();
  expect(screen.getByRole("button", { name: "刷新记录" })).toBeEnabled();
  cleanup();

  // R2 P2-3: non-string optics.geometry must be rejected as malformed backing row (no React #31 crash).
  spy.mockImplementation(async url => {
    if (url === `${base}backings`) {
      return { data: { backings: [{ ...anchor, side: "white", ...pair.white, optics: { channel_kind: "bands", geometry: { bad: 1 } } }] } };
    }
    return { data: url.startsWith(base) ? replies[url.slice(base.length)] : { status: "ok" } };
  });
  render(<MeasurementRecordsPanel />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取本地记录");
  expect(screen.getByText(/conflict-42/)).toBeVisible();
});

it("protects non-measurement plugins, blocks stale upgrade clicks, coalesces/revokes late desktop owners, and handles abort/superseded errors", async () => {
  // R2 P1-A: non-measurement serial+ui registry plugin must stay live and untouched.
  const otherHardware: V3PluginManifest = {
    manifestVersion: 3, id: "lab.serial_ui", version: "1.0.0", entry: "hw.mjs",
    nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
    requiredCapabilities: ["serial", "ui"], source: "registry",
  };
  const hwDispose = vi.fn();
  await runtime.activate(otherHardware, {
    moduleLoader: async () => ({
      activate(host) {
        host.ui.register({ id: "hw", slot: "workspace.tab", title: "HW" });
      },
      dispose: hwDispose,
    }),
  });
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(validCatalogFor(otherHardware))));
  await expect(offerMeasurement({ kind: "backing_pair_create" })).resolves.toEqual({ status: "no_plugin" });
  expect(hwDispose).not.toHaveBeenCalled();
  expect(runtime.getActiveInstance(otherHardware.id)).not.toBeNull();
  await runtime.dispose(otherHardware.id);

  // R2 P1-1: old click during 1.0.0 -> 1.0.1 upgrade must NOT deliver to 1.0.1 or dispose 1.0.1.
  const v1Offer = vi.fn();
  const v2Offer = vi.fn();
  const v2Dispose = vi.fn();
  await runtime.activate(meter, { moduleLoader: async () => ({ activate() {}, onJobOffer: v1Offer }) });
  let resolveUpgradeCatalog!: (r: Response) => void;
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(r => { resolveUpgradeCatalog = r; })));
  const staleUpgradeClick = offerMeasurement({ kind: "backing_pair_create" });
  const meterV2: V3PluginManifest = { ...meter, version: "1.0.1" };
  await runtime.activate(meterV2, { moduleLoader: async () => ({ activate() {}, onJobOffer: v2Offer, dispose: v2Dispose }) });
  resolveUpgradeCatalog(Response.json(validCatalogFor(meterV2)));
  await expect(staleUpgradeClick).resolves.toEqual({ status: "no_plugin" });
  expect(v1Offer).not.toHaveBeenCalled();
  expect(v2Offer).not.toHaveBeenCalled();
  expect(v2Dispose).not.toHaveBeenCalled();
  expect(runtime.getActiveInstance(meter.id)?.manifest.version).toBe("1.0.1");
  await runtime.dispose(meter.id);

  // R2 P1-B: held registerPluginOwner resolving after dispose must be immediately revoked; concurrent calls coalesce to 1.
  let resolveReg!: (res: { ok: boolean; ownerInstanceId: string }) => void;
  const registerPluginOwner = vi.fn(() => new Promise<{ ok: boolean; ownerInstanceId: string }>(r => { resolveReg = r; }));
  const revokePluginOwner = vi.fn(async () => ({ ok: true }));
  (window as unknown as Record<string, unknown>).electronAPI = {
    serial: { registerPluginOwner, revokePluginOwner },
  };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(validCatalogFor(meter))));
  const rawActivate = runtime.activate.bind(runtime);
  const actSpy = vi.spyOn(runtime, "activate").mockImplementation((manifest, options) =>
    rawActivate(manifest, { ...options, moduleLoader: async () => ({ activate() {}, onJobOffer() {} }) }));
  const lateRegOffer = offerMeasurement({ kind: "backing_pair_create" });
  await waitFor(() => expect(registerPluginOwner).toHaveBeenCalledOnce());
  await runtime.dispose(meter.id);
  resolveReg({ ok: true, ownerInstanceId: "late-owner" });
  await expect(lateRegOffer).resolves.toEqual({ status: "no_plugin" });
  expect(revokePluginOwner).toHaveBeenCalledWith("late-owner");
  delete (window as unknown as Record<string, unknown>).electronAPI;
  actSpy.mockRestore();

  // R2 P2-1: onJobOffer resolving normally upon abort during dispose must return false (never delivered).
  let releaseOffer!: () => void;
  await runtime.activate(meter, {
    moduleLoader: async () => ({
      activate(_host, signal) {
        signal.addEventListener("abort", () => releaseOffer?.());
      },
      onJobOffer() {
        return new Promise<void>(r => { releaseOffer = r; });
      },
    }),
  });
  const pendingDispatch = runtime.dispatchJobOffer(meter.id, { job_id: "aborted-job", kind: "backing_pair_create" });
  await waitFor(() => expect(releaseOffer).toBeTypeOf("function"));
  await runtime.dispose(meter.id);
  await expect(pendingDispatch).resolves.toBe(false);

  // R2 P2-2: stale click whose fetch rejects AFTER a newer click must resolve to superseded, not throw.
  let rejectSlowFetch!: (err: Error) => void;
  const fetchMock = vi.fn()
    .mockImplementationOnce(() => new Promise<Response>((_res, rej) => { rejectSlowFetch = rej; }))
    .mockImplementationOnce(async () => Response.json({ verified: true, installed: {}, index: { modules: [] } }));
  vi.stubGlobal("fetch", fetchMock);
  const clickA = offerMeasurement({ kind: "backing_pair_create" });
  const clickB = offerMeasurement({ kind: "backing_pair_create" });
  await expect(clickB).resolves.toEqual({ status: "no_plugin" });
  rejectSlowFetch(new Error("network failed"));
  await expect(clickA).resolves.toEqual({ status: "superseded" });
});

it("renders native transmission and prediction without inventing a Lab comparison", async () => {
  const native = {
    ...payload, observations: [{ transmittance_ratio: [0.42, 0.31] }],
    prediction: { model_version: "native-v1", predicted_native: [0.41, 0.32] },
  };
  vi.spyOn(apiClient, "get").mockImplementation(async url => ({
    data: url.endsWith("recipe-validations")
      ? { records: [{ receipt: { record_id: "native" }, payload: native }] }
      : replies[url.slice(base.length)],
  }));
  render(<MeasurementRecordsPanel />);
  const validation = (await screen.findByText(/native-v1/)).closest("li")!;
  expect(validation).toHaveTextContent("0.41, 0.32");
  expect(validation).not.toHaveTextContent(/Lab|ΔE/);
});
