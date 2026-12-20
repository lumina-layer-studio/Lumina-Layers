import { evaluateWorkshopVersionPolicy } from "./policy";

interface CatalogV3Version {
  version: string;
  sha256: string;
  manifestSha256: string;
  nativeApi: { min: string; maxExclusive: string };
  luminaVersion: { min: string; maxExclusive?: string | null };
  requiredCapabilities?: string[];
  platforms?: string[];
  hardwareMatch?: { device_models?: string[] } | null;
  reviewScope?: string[];
  state: "active" | "deprecated" | "blocked";
  revocation?: { reasonCode?: string; severity?: string } | null;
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
  intact: boolean;
  package_sha256: string;
  manifest_sha256: string;
  required_capabilities?: string[];
  entry?: string | null;
}

interface EffectiveRevocationDto {
  moduleId: string;
  version: string;
  reasonCode: string;
  severity: string;
  revokedAtSequence?: number;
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
  effective_revocations?: Record<string, EffectiveRevocationDto>;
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
  if (!inst.intact) {
    return { ok: false, reason: "module_integrity_failed" };
  }
  if (inst.version !== expectedVersion) {
    return { ok: false, reason: "module_version_mismatch" };
  }
  if (activeInstanceVersion && activeInstanceVersion !== inst.version) {
    return { ok: false, reason: "active_instance_version_stale" };
  }
  const revKey = `${moduleId}@${inst.version}`;
  const ledgerRev = catalog.effective_revocations?.[revKey];
  if (ledgerRev) {
    const policy = evaluateWorkshopVersionPolicy({
      state: "blocked",
      revocationReasonCode: ledgerRev.reasonCode,
      revocationSeverity: ledgerRev.severity,
      operation: "run_existing",
      installedIntact: inst.intact,
    });
    if (!policy.allowed) {
      return { ok: false, reason: `module_revoked_${ledgerRev.reasonCode}` };
    }
  }
  let requiredCapabilities = inst.required_capabilities;
  let verifiedEntry: string | undefined =
    typeof inst.entry === "string" && inst.entry.trim().length > 0
      ? inst.entry
      : undefined;
  let verifiedNativeApi: { min: string; maxExclusive: string } | undefined;
  if (inst.source === "registry") {
    if (!catalog.verified || !catalog.index) {
      return { ok: false, reason: "catalog_unverified" };
    }
    const mod = catalog.index.modules.find((m) => m.moduleId === moduleId);
    const regVer = mod?.versions.find((v) => v.version === inst.version);
    if (!regVer) {
      return { ok: false, reason: "version_not_in_verified_catalog" };
    }
    if (
      regVer.sha256 !== inst.package_sha256
      || regVer.manifestSha256 !== inst.manifest_sha256
    ) {
      return { ok: false, reason: "module_digest_mismatch" };
    }
    const policy = evaluateWorkshopVersionPolicy({
      state: regVer.state,
      revocationReasonCode: regVer.revocation?.reasonCode ?? null,
      revocationSeverity: regVer.revocation?.severity ?? null,
      operation: "run_existing",
      installedIntact: inst.intact,
    });
    if (!policy.allowed) {
      return { ok: false, reason: "module_blocked_by_policy" };
    }
    requiredCapabilities = regVer.requiredCapabilities?.filter(
      (cap) => inst.required_capabilities?.includes(cap) ?? true,
    );
    if (typeof (regVer as { entry?: unknown }).entry === "string") {
      verifiedEntry = (regVer as { entry?: string }).entry;
    }
    if (regVer.nativeApi && typeof regVer.nativeApi.min === "string") {
      verifiedNativeApi = {
        min: regVer.nativeApi.min,
        maxExclusive: regVer.nativeApi.maxExclusive || "2.0.0",
      };
    }
  }
  return {
    ok: true,
    source: inst.source,
    entry: verifiedEntry,
    nativeApi: verifiedNativeApi,
    requiredCapabilities,
  };
}
