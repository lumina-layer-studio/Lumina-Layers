import type { InstalledWorkshopModule } from "../../api/workshop";
import { ensureWorkshopV3Bootstrapped } from "./bootstrap";
import { workshopV3Runtime } from "./loader";

interface DesktopRuntimeInfo {
  mode: "desktop-secure";
  safeMode: boolean;
}

interface InstalledV3Snapshot {
  entry?: string | null;
  required_capabilities?: string[];
}

function moduleVersionDetail(module: InstalledWorkshopModule, version: string) {
  return module.version_details.find((detail) => detail.version === version) ?? null;
}

async function isDesktopSafeMode(): Promise<boolean> {
  const electronApi = (
    window as unknown as {
      electronAPI?: { getWorkshopRuntimeMode?: () => Promise<DesktopRuntimeInfo> };
    }
  ).electronAPI;
  if (electronApi?.getWorkshopRuntimeMode === undefined) {
    return false;
  }
  try {
    const result = await electronApi.getWorkshopRuntimeMode();
    return result.safeMode === true;
  } catch {
    return false;
  }
}

export async function hydrateWorkspaceTabs(): Promise<void> {
  try {
    if (await isDesktopSafeMode()) {
      return;
    }
    const [modulesResp, catalogResp] = await Promise.all([
      fetch("/api/workshop/v1/modules").catch(() => null),
      fetch("/api/workshop/v1/v3/catalog").catch(() => null),
    ]);
    if (!modulesResp?.ok || !catalogResp?.ok) {
      return;
    }
    const modulesData = (await modulesResp.json()) as { modules?: InstalledWorkshopModule[] };
    const modules = Array.isArray(modulesData.modules) ? modulesData.modules : [];
    const catalogData = (await catalogResp.json()) as {
      installed?: Record<string, InstalledV3Snapshot>;
    };
    await ensureWorkshopV3Bootstrapped();
    for (const module of modules) {
      if (!module.enabled || module.active_version === null) {
        continue;
      }
      const detail = moduleVersionDetail(module, module.active_version);
      if (detail?.manifest_version !== 3) {
        continue;
      }
      const snapshot = catalogData.installed?.[module.module_id];
      const entry = typeof snapshot?.entry === "string" ? snapshot.entry.trim() : "";
      if (!entry) {
        continue;
      }
      const requiredCapabilities = Array.isArray(snapshot?.required_capabilities)
        ? snapshot.required_capabilities
        : [];
      if (requiredCapabilities.includes("serial")) {
        continue;
      }
      if (workshopV3Runtime.getActiveInstance(module.module_id)) {
        continue;
      }
      try {
        await workshopV3Runtime.activate({
          manifestVersion: 3,
          id: module.module_id,
          version: module.active_version,
          entry,
          nativeApi: {
            min: detail.workshop_api_min,
            maxExclusive: detail.workshop_api_max_exclusive,
          },
          requiredCapabilities,
          source: module.source,
        });
      } catch {
        // Isolate individual plugin hydration failures.
      }
    }
  } catch {
    // Cold start must never fail because workshop hydration is unavailable.
  }
}
