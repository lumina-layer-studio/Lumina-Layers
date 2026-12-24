interface CatalogV3Version {
  version: string;
  sha256?: string;
  manifestSha256?: string;
  nativeApi: { min: string; maxExclusive: string };
  luminaVersion: { min: string; maxExclusive?: string | null };
  requiredCapabilities?: string[];
  platforms?: string[];
  hardwareMatch?: { device_models?: string[] } | null;
  state?: string;
}

interface CatalogV3Module {
  moduleId: string;
  publisher: string;
  name: { "zh-CN": string; "en-US": string };
  summary: { "zh-CN": string; "en-US": string };
  versions: CatalogV3Version[];
}

interface InstalledV3SnapshotDto {
  module_id: string;
  version: string;
  source: string;
  enabled: boolean;
  required_capabilities?: string[];
  entry?: string | null;
}

export interface V3CatalogResponseDto {
  verified: boolean;
  last_verified_at: string | null;
  host_native_api: string;
  host_lumina_version: string;
  index: {
    schemaVersion: number;
    sequence: number;
    modules: CatalogV3Module[];
  } | null;
  installed: Record<string, InstalledV3SnapshotDto>;
}

export interface LiveHandoffVerificationResult {
  ok: boolean;
  reason?: string;
  source?: string;
  requiredCapabilities?: string[];
  entry?: string;
  nativeApi?: { min: string; maxExclusive: string };
}

export function verifyInstalledModule(
  catalog: V3CatalogResponseDto,
  moduleId: string,
  expectedVersion: string,
  activeInstanceVersion?: string | null,
): LiveHandoffVerificationResult {
  const inst = catalog.installed?.[moduleId];
  if (!inst) {
    return { ok: false, reason: "module_not_installed" };
  }
  if (!inst.enabled) {
    return { ok: false, reason: "module_not_enabled" };
  }
  if (inst.version !== expectedVersion) {
    return { ok: false, reason: "module_version_mismatch" };
  }
  if (activeInstanceVersion && activeInstanceVersion !== inst.version) {
    return { ok: false, reason: "active_instance_version_stale" };
  }
  let requiredCapabilities = inst.required_capabilities;
  let entry: string | undefined =
    typeof inst.entry === "string" && inst.entry.trim().length > 0
      ? inst.entry
      : undefined;
  let nativeApi: { min: string; maxExclusive: string } | undefined;
  const mod = catalog.index?.modules.find((m) => m.moduleId === moduleId);
  const regVer = mod?.versions.find((v) => v.version === inst.version);
  if (regVer) {
    if (!requiredCapabilities && regVer.requiredCapabilities) {
      requiredCapabilities = regVer.requiredCapabilities;
    }
    if (typeof (regVer as { entry?: unknown }).entry === "string") {
      entry = (regVer as { entry?: string }).entry;
    }
    if (regVer.nativeApi && typeof regVer.nativeApi.min === "string") {
      nativeApi = {
        min: regVer.nativeApi.min,
        maxExclusive: regVer.nativeApi.maxExclusive || "2.0.0",
      };
    }
  }
  return {
    ok: true,
    source: inst.source,
    entry,
    nativeApi,
    requiredCapabilities,
  };
}
