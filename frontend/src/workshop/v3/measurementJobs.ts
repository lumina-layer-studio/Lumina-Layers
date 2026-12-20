import { createRandomId } from "../../utils/randomId";
import { verifyInstalledModule, type V3CatalogResponseDto } from "./installedModules";
import { workshopV3Runtime as runtime, type MeasurementJobOffer } from "./loader";

async function selectMeter(): Promise<string | null> {
  const active = runtime.activeMeasurementModule();
  if (active) return active;

  const response = await fetch("/api/workshop/v1/v3/catalog");
  if (!response.ok) throw new Error(String(response.status));
  const catalog: V3CatalogResponseDto = await response.json();
  for (const inst of Object.values(catalog.installed)) {
    if (inst.source !== "registry") continue;
    const id = inst.module_id;
    const current = runtime.getActiveInstance(id);
    const verified = verifyInstalledModule(catalog, id, inst.version, current?.manifest.version);
    const caps = verified.requiredCapabilities;
    if (!verified.ok || !caps?.includes("serial") || !caps.includes("materials")) continue;
    if (!current) {
      await runtime.activate({
        manifestVersion: 3, id, version: inst.version, source: "registry",
        entry: verified.entry ?? "index.js", requiredCapabilities: caps,
        nativeApi: verified.nativeApi ?? { min: "1.0.0", maxExclusive: "2.0.0" },
      }, { reuseActive: true });
    }
    const selected = runtime.activeMeasurementModule();
    if (selected) return selected;
  }
  return null;
}

export async function offerMeasurement(job: Omit<MeasurementJobOffer, "job_id">) {
  const id = await selectMeter();
  if (!id) return null;
  const delivered = await runtime.dispatchJobOffer(id, { ...job, job_id: createRandomId() });
  return delivered ? id : null;
}
