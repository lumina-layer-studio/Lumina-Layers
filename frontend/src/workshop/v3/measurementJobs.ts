import { createRandomId } from "../../utils/randomId";
import { verifyInstalledModule, type V3CatalogResponseDto } from "./installedModules";
import { workshopV3Runtime as runtime, type MeasurementJobOffer } from "./loader";

interface DesktopSerialRegistrationBridge {
  registerPluginOwner?: (args: {
    ownerInstanceId: string;
    moduleId: string;
    version: string;
    capabilities: string[];
  }) => Promise<{ ok: boolean; ownerInstanceId?: string; error?: string }>;
  revokePluginOwner?: (ownerInstanceId: string) => Promise<unknown> | unknown;
}

export type OfferMeasurementOutcome =
  | { status: "delivered"; moduleId: string }
  | { status: "no_plugin" }
  | { status: "superseded" };

let latestOfferSeq = 0;
const pendingDesktopRegistrations = new Map<string, Promise<string>>();

async function ensureDesktopSerialOwner(
  moduleId: string,
  instanceKey: string,
  version: string,
  capabilities: string[],
): Promise<boolean> {
  if (runtime.hasDesktopSerialOwner(moduleId, instanceKey)) return true;
  const desktopSerial =
    typeof window !== "undefined"
      ? (window as unknown as { electronAPI?: { serial?: DesktopSerialRegistrationBridge } })
          .electronAPI?.serial
      : undefined;
  if (!desktopSerial || typeof desktopSerial.registerPluginOwner !== "function") return true;

  let inflight = pendingDesktopRegistrations.get(instanceKey);
  const isCreator = !inflight;
  if (!inflight) {
    inflight = desktopSerial
      .registerPluginOwner({
        ownerInstanceId: instanceKey,
        moduleId,
        version,
        capabilities,
      })
      .then((res) => {
        if (!res.ok) {
          throw new Error(res.error || "serial_owner_unauthorized");
        }
        return res.ownerInstanceId || instanceKey;
      });
    pendingDesktopRegistrations.set(instanceKey, inflight);
    void inflight.finally(() => {
      if (pendingDesktopRegistrations.get(instanceKey) === inflight) {
        pendingDesktopRegistrations.delete(instanceKey);
      }
    });
  }

  const boundOwnerId = await inflight;
  if (runtime.hasDesktopSerialOwner(moduleId, instanceKey)) return true;
  const bound = runtime.bindDesktopSerialOwnerIfMatch(moduleId, instanceKey, boundOwnerId);
  if (!bound) {
    if (isCreator && typeof desktopSerial.revokePluginOwner === "function") {
      await Promise.resolve(desktopSerial.revokePluginOwner(boundOwnerId)).catch(() => {});
    }
    return false;
  }
  return true;
}

async function selectVerifiedMeter(
  seq: number,
): Promise<{ moduleId: string; instanceKey: string } | "superseded" | null> {
  const preActive = runtime.listActiveMeasurementCandidates();
  const preActiveMeasurementIds = new Set(preActive.map((item) => item.moduleId));
  const preActiveInstances = runtime.snapshotActiveInstances();
  const preGenerations = runtime.snapshotModuleGenerations();

  const response = await fetch("/api/workshop/v1/v3/catalog");
  if (seq !== latestOfferSeq) return "superseded";
  if (!response.ok) throw new Error(String(response.status));
  const catalog: V3CatalogResponseDto = await response.json();
  if (seq !== latestOfferSeq) return "superseded";

  const installed = catalog.installed ?? {};
  const orderedIds: string[] = [];
  const seen = new Set<string>();
  for (const item of preActive) {
    if (!seen.has(item.moduleId)) {
      seen.add(item.moduleId);
      orderedIds.push(item.moduleId);
    }
  }
  for (const inst of Object.values(installed)) {
    if (!seen.has(inst.module_id)) {
      seen.add(inst.module_id);
      orderedIds.push(inst.module_id);
    }
  }

  for (const id of orderedIds) {
    if (seq !== latestOfferSeq) return "superseded";
    const rec = installed[id];
    const preInst = preActiveInstances.get(id);
    const preGen = preGenerations.get(id) ?? 0;
    const current = runtime.getActiveInstance(id);

    if (!rec || rec.source !== "registry") {
      continue;
    }

    // If an instance was already active at click time and was later replaced, restarted, or
    // disposed before catalog verification finished, never deliver this stale click to the new
    // instance or dispose the new instance based on a pre-change snapshot.
    if (preInst && (!current || current.instanceKey !== preInst.instanceKey)) {
      continue;
    }

    const verified = verifyInstalledModule(catalog, id, rec.version, current?.manifest.version);
    const caps = verified.requiredCapabilities;
    if (!verified.ok) {
      // Only clean up an active registry measurement plugin that still matches the click snapshot.
      if (
        preInst
        && preActiveMeasurementIds.has(id)
        && current?.instanceKey === preInst.instanceKey
        && current.manifest.source === "registry"
      ) {
        await runtime.disposeIfInstance(id, preInst.instanceKey);
      }
      continue;
    }
    if (!caps?.includes("serial") || !caps.includes("materials")) {
      // Valid non-measurement plugin (e.g. serial + ui): leave it untouched.
      continue;
    }

    if (!preInst && !current && runtime.getModuleGeneration(id) !== preGen) {
      // Module was created/disposed while catalog fetch was in flight; never reactivate silently.
      continue;
    }

    let instanceKey: string;
    const coldStart = !current;
    if (current) {
      if (current.manifest.source !== "registry" || current.manifest.version !== rec.version) {
        continue;
      }
      const ready = await runtime.waitForInstanceReady(id, current.instanceKey);
      if (seq !== latestOfferSeq) return "superseded";
      if (!ready) continue;
      instanceKey = current.instanceKey;
    } else {
      try {
        instanceKey = await runtime.activate(
          {
            manifestVersion: 3,
            id,
            version: rec.version,
            source: "registry",
            entry: verified.entry ?? "index.js",
            requiredCapabilities: caps,
            nativeApi: verified.nativeApi ?? { min: "1.0.0", maxExclusive: "2.0.0" },
          },
          { reuseActive: true, expectedGeneration: preGen },
        );
      } catch (err) {
        if (seq !== latestOfferSeq) return "superseded";
        if (err instanceof Error && err.message.includes("superseded")) continue;
        throw err;
      }
    }

    if (seq !== latestOfferSeq) return "superseded";
    const live = runtime.getActiveInstance(id);
    if (!live || live.instanceKey !== instanceKey) continue;

    try {
      const boundOk = await ensureDesktopSerialOwner(id, instanceKey, rec.version, caps);
      if (!boundOk) continue;
    } catch (err) {
      if (coldStart) {
        await runtime.disposeIfInstance(id, instanceKey);
      }
      if (seq !== latestOfferSeq) return "superseded";
      throw err;
    }
    if (seq !== latestOfferSeq) return "superseded";

    const canReceive = runtime
      .listActiveMeasurementCandidates()
      .some((item) => item.moduleId === id && item.instanceKey === instanceKey);
    if (canReceive) {
      return { moduleId: id, instanceKey };
    }
  }
  return null;
}

export async function offerMeasurement(
  job: Omit<MeasurementJobOffer, "job_id">,
): Promise<OfferMeasurementOutcome> {
  const seq = ++latestOfferSeq;
  try {
    const target = await selectVerifiedMeter(seq);
    if (target === "superseded" || seq !== latestOfferSeq) {
      return { status: "superseded" };
    }
    if (!target) {
      return { status: "no_plugin" };
    }
    const delivered = await runtime.dispatchJobOffer(
      target.moduleId,
      { ...job, job_id: createRandomId() },
      {
        expectedInstanceKey: target.instanceKey,
        shouldCancel: () => seq !== latestOfferSeq,
      },
    );
    if (seq !== latestOfferSeq) {
      return { status: "superseded" };
    }
    return delivered
      ? { status: "delivered", moduleId: target.moduleId }
      : { status: "no_plugin" };
  } catch (err) {
    if (seq !== latestOfferSeq) {
      return { status: "superseded" };
    }
    throw err;
  }
}
