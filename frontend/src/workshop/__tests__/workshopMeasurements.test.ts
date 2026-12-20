import { describe, expect, it, vi } from "vitest";
import { createV3HostApi, type Measurement } from "../v3/hostApi";

const capture: Measurement = {
  schema: "lumina.measurement/v1", source_scope: "meter:1", op_id: "42",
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
    const receipt = { status, op_id: "42", source_scope: "meter:1", payload_hash: "abc", ...fields };
    const fetchImpl = vi.fn(async () => Response.json(receipt, { status: code }));
    await expect(createHost(fetchImpl).api.materials.submitMeasurement(capture)).resolves.toEqual(receipt);
    expect(fetchImpl).toHaveBeenCalledWith("/test/v3/measurements", expect.objectContaining({
      method: "POST", body: JSON.stringify(capture),
    }));
  });

  it("keeps unexpected responses out of the acknowledgement path and strips allow_source_override", async () => {
    const host = createHost(async () => Response.json({ detail: "Invalid unit" }, { status: 422 }));
    await expect(host.api.materials.submitMeasurement(capture)).rejects.toThrow("Invalid unit");
    const stale = createHost(async () => Response.json({
      source_scope: "meter:1", op_id: "41", status: "stored", record_id: "1", revision: "v1", payload_hash: "abc",
    }));
    await expect(stale.api.materials.submitMeasurement(capture)).rejects.toThrow("submission failed");
    const incompleteConflict = createHost(async () => Response.json({
      source_scope: "meter:1", op_id: "42", status: "conflict", payload_hash: "", record_id: "1", conflict_id: "2",
    }, { status: 409 }));
    await expect(incompleteConflict.api.materials.submitMeasurement(capture)).rejects.toThrow("409");
    const nonStringErr = createHost(async () => Response.json({
      source_scope: "meter:1", op_id: "42", status: "storage_error", payload_hash: "abc", error: 123,
    }, { status: 503 }));
    await expect(nonStringErr.api.materials.submitMeasurement(capture)).rejects.toThrow("503");
    const blankErr = createHost(async () => Response.json({
      source_scope: "meter:1", op_id: "42", status: "storage_error", payload_hash: "abc", error: "   ",
    }, { status: 503 }));
    await expect(blankErr.api.materials.submitMeasurement(capture)).rejects.toThrow("503");
    const blankConflict = createHost(async () => Response.json({
      source_scope: "meter:1", op_id: "42", status: "conflict", payload_hash: "abc", record_id: "1", conflict_id: " \t ",
    }, { status: 409 }));
    await expect(blankConflict.api.materials.submitMeasurement(capture)).rejects.toThrow("409");
    const foreignScope = createHost(async () => Response.json({}));
    await expect(foreignScope.api.materials.submitMeasurement({ ...capture, source_scope: "meter.a" })).rejects.toThrow("source_scope");
    let sentBody = "";
    const stripHost = createHost(async (_u, init) => {
      sentBody = String(init?.body ?? "");
      return Response.json({ status: "stored", op_id: "42", source_scope: "meter:1", payload_hash: "abc", record_id: "1", revision: "v1", target: "inbox" });
    });
    await stripHost.api.materials.submitMeasurement({ ...capture, allow_source_override: true });
    expect(JSON.parse(sentBody)).not.toHaveProperty("allow_source_override");
  });

  it("checks every query and submission before and after transport", async () => {
    const fetchImpl = vi.fn(async () => Response.json({ backings: ["v1"], records: ["data"] }));
    const host = createHost(fetchImpl);
    const api = host.api.materials;
    await expect(api.listBackings()).resolves.toEqual(["v1"]);
    await expect(api.listInbox()).resolves.toEqual(["data"]);
    await expect(api.listRecipeValidations()).resolves.toEqual(["data"]);
    await expect(api.listConflicts()).resolves.toEqual(["data"]);
    expect(fetchImpl).toHaveBeenCalledWith("/test/v3/backings", { method: "GET" });
    for (const path of ["measurements/inbox", "recipe-validations", "measurements/conflicts"]) {
      expect(fetchImpl).toHaveBeenCalledWith(`/test/v3/${path}?source_scope_prefix=meter`, { method: "GET" });
    }
    let resolveDelayed!: (r: Response) => void;
    const delayedHost = createHost(() => new Promise<Response>((r) => { resolveDelayed = r; }));
    const inFlight = delayedHost.api.materials.listInbox();
    delayedHost.revokePermissionsAndRegistrations();
    resolveDelayed(Response.json({ records: ["secret"] }));
    await expect(inFlight).rejects.toThrow(/revoked/);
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
