import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../../App";
import apiClient from "../../api/client";
import MeasurementRecordsPanel from "../../components/materialWorkbench/MeasurementRecordsPanel";
import { useWidgetStore } from "../../stores/widgetStore";
import { WebSerialLeaseController } from "../serial/webSerialAdapter";
import { workshopV3Runtime as runtime, type V3PluginManifest } from "../v3/loader";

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

it("activates only a verified installed meter on demand and reuses it for the next job", async () => {
  mockReads();
  const info = { version: meter.version, sha256: "package", manifestSha256: "manifest",
    requiredCapabilities: meter.requiredCapabilities, state: "active" };
  const catalog = {
    verified: true,
    installed: {
      [meter.id]: { module_id: meter.id, source: meter.source, version: meter.version, entry: meter.entry,
        enabled: true, intact: true, package_sha256: "broken", manifest_sha256: "manifest" },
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
  catalog.installed[meter.id].package_sha256 = info.sha256;
  fireEvent.click(create);
  await waitFor(() => expect(onJobOffer).toHaveBeenCalledWith({ kind: "backing_pair_create", job_id: expect.any(String) }));
  expect(runtime.getActiveInstance(meter.id)?.manifest.entry).toBe(meter.entry);
  fireEvent.click(screen.getByRole("button", { name: "复测白背板" }));
  await waitFor(() => expect(onJobOffer).toHaveBeenCalledTimes(2));
  expect(onJobOffer.mock.calls[1][0].job_id).not.toBe(onJobOffer.mock.calls[0][0].job_id);
  expect(start).toHaveBeenCalledOnce();
  expect(readCatalog).toHaveBeenCalledTimes(2);
});
