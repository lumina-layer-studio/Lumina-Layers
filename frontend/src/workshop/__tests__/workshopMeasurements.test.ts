import { describe, expect, it, vi } from "vitest";
import { createV3HostApi, type Measurement } from "../v3/hostApi";

const capture: Measurement = {
  schema: "lumina.measurement/v1", source_scope: "meter.1", op_id: "42",
  captured_at: "2026-12-20T01:02:03Z", device: { model: "meter", transport: "usb" },
  optics: { unit: "reflectance_ratio", channel_kind: "bands", geometry: "45/0" },
  observations: [{ reflectance_ratio: [1.35] }],
};

function createHost(fetchImpl: typeof fetch, capabilities = ["materials"]) {
  return createV3HostApi({
    fetchImpl, instanceKey: "meter:1", version: "1", moduleId: "meter", apiBaseUrl: "/test/",
    grantedCapabilities: new Set(capabilities),
  });
}

describe("measurement delivery", () => {
  it.each([
    [200, "stored", { record_id: "1", revision: "v1", target: "inbox" }],
    [200, "duplicate_stored", { record_id: "1", revision: "v1", target: "inbox" }],
    [409, "conflict", { record_id: "1", conflict_id: "2" }],
    [503, "storage_error", { error: "Keep the queue" }],
  ] as const)("returns the %i %s receipt", async (code, status, fields) => {
    const receipt = { status, op_id: "42", source_scope: "meter.1", payload_hash: "abc", ...fields };
    const fetchImpl = vi.fn(async () => Response.json(receipt, { status: code }));
    await expect(createHost(fetchImpl).api.materials.submitMeasurement(capture)).resolves.toEqual(receipt);
    expect(fetchImpl).toHaveBeenCalledWith("/test/v3/measurements", expect.objectContaining({
      method: "POST", body: JSON.stringify(capture),
    }));
  });

  it("keeps unexpected responses out of the acknowledgement path", async () => {
    const host = createHost(async () => Response.json({ detail: "Invalid unit" }, { status: 422 }));
    await expect(host.api.materials.submitMeasurement(capture)).rejects.toThrow("422");
    const stale = createHost(async () => Response.json({
      source_scope: "meter.1", op_id: "41", status: "stored", record_id: "1", revision: "v1", payload_hash: "abc",
    }));
    await expect(stale.api.materials.submitMeasurement(capture)).rejects.toThrow("submission failed");
  });

  it("checks every query and submission before using the transport", async () => {
    const fetchImpl = vi.fn(async () => Response.json({ backings: ["v1"], records: ["data"] }));
    const host = createHost(fetchImpl);
    const api = host.api.materials;
    await expect(api.listBackings()).resolves.toEqual(["v1"]);
    await expect(api.listInbox()).resolves.toEqual(["data"]);
    await expect(api.listRecipeValidations()).resolves.toEqual(["data"]);
    await expect(api.listConflicts()).resolves.toEqual(["data"]);
    for (const path of ["backings", "measurements/inbox", "recipe-validations", "measurements/conflicts"]) {
      expect(fetchImpl).toHaveBeenCalledWith(`/test/v3/${path}`, { method: "GET" });
    }
    host.revokePermissionsAndRegistrations();
    for (const blocked of [api, createHost(fetchImpl, []).api.materials]) {
      await expect(blocked.submitMeasurement(capture)).rejects.toThrow(/revoked|not granted/);
      for (const query of [blocked.listInbox, blocked.listRecipeValidations, blocked.listConflicts, blocked.listBackings]) {
        await expect(query()).rejects.toThrow(/revoked|not granted/);
      }
    }
    expect(fetchImpl).toHaveBeenCalledTimes(4);
  });
});
