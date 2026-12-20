import React, { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "../../i18n/context";
import Button from "../../components/ui/Button";
import { workshopSerialCoordinator } from "../serial/serialBridge";
import type { HelloProbeOutcome, SerialErrorCode, SerialTransportKind } from "../serial/types";
import { evaluateWorkshopVersionPolicy } from "./policy";

export interface HardwareMatchCandidateDto {
  module_id: string;
  publisher: string;
  name: { "zh-CN": string; "en-US": string };
  summary: { "zh-CN": string; "en-US": string };
  version: string;
  installed: boolean;
  installed_version: string | null;
  enabled: boolean;
  update_required: boolean;
  same_context_code_warning: boolean;
  required_capabilities: string[];
  device_hint_match: boolean;
  action: "connect" | "enable_and_connect" | "update_and_connect" | "install_and_connect" | "offline_install_later";
  last_verified_at: string | null;
}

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

const SUPPORTED_CAPS = new Set(["serial", "materials", "optical", "ui", "storage", "workflow/1"]);

function parseSemverParts(raw: string): {
  core: [number, number, number];
  prerelease: string[];
} {
  const withoutBuild = raw.split("+", 1)[0];
  const dashIdx = withoutBuild.indexOf("-");
  const coreStr = dashIdx >= 0 ? withoutBuild.slice(0, dashIdx) : withoutBuild;
  const preStr = dashIdx >= 0 ? withoutBuild.slice(dashIdx + 1) : "";
  const nums = coreStr.split(".").map((n) => Number.parseInt(n, 10));
  return {
    core: [nums[0] ?? 0, nums[1] ?? 0, nums[2] ?? 0],
    prerelease: preStr ? preStr.split(".") : [],
  };
}

/**
 * Strict SemVer 2.0.0 precedence comparison (aligned with Python core.workshop.models.compare_semver).
 * Release versions (e.g. 1.0.0) are strictly greater than pre-release versions (e.g. 1.0.0-rc.1).
 */
export function compareSemver(a: string, b: string): number {
  const pa = parseSemverParts(a);
  const pb = parseSemverParts(b);
  for (let i = 0; i < 3; i += 1) {
    if (pa.core[i] !== pb.core[i]) return pa.core[i] - pb.core[i];
  }
  const aHasPre = pa.prerelease.length > 0;
  const bHasPre = pb.prerelease.length > 0;
  if (!aHasPre && !bHasPre) return 0;
  if (!aHasPre && bHasPre) return 1;
  if (aHasPre && !bHasPre) return -1;

  const len = Math.max(pa.prerelease.length, pb.prerelease.length);
  for (let i = 0; i < len; i += 1) {
    const ai = pa.prerelease[i];
    const bi = pb.prerelease[i];
    if (ai === undefined) return -1;
    if (bi === undefined) return 1;
    if (ai === bi) continue;
    const aNum = /^\d+$/.test(ai);
    const bNum = /^\d+$/.test(bi);
    if (aNum && bNum) {
      const diff = Number.parseInt(ai, 10) - Number.parseInt(bi, 10);
      if (diff !== 0) return diff;
    } else if (aNum && !bNum) {
      return -1;
    } else if (!aNum && bNum) {
      return 1;
    } else {
      return ai < bi ? -1 : 1;
    }
  }
  return 0;
}

export interface LiveHandoffVerificationResult {
  ok: boolean;
  reason?: string;
  source?: string;
  requiredCapabilities?: string[];
  entry?: string;
  nativeApi?: { min: string; maxExclusive: string };
}

/**
 * Live server-side re-verification right before handing off a serial lease to a plugin.
 * Verifies exact enabled version, package/manifest SHA-256 digests, integrity, and effective revocations.
 */
export async function verifyV3ModuleBeforeHandoff(
  moduleId: string,
  expectedVersion: string,
  activeInstanceVersion?: string | null,
  fetchImpl: typeof fetch = fetch,
): Promise<LiveHandoffVerificationResult> {
  const resp = await fetchImpl("/api/workshop/v1/v3/catalog", { method: "GET" });
  if (!resp.ok) {
    return { ok: false, reason: `catalog_unavailable_${resp.status}` };
  }
  const catalog = (await resp.json()) as V3CatalogResponseDto;
  return verifyInstalledModule(catalog, moduleId, expectedVersion, activeInstanceVersion);
}

function verifyInstalledModule(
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

function versionInRange(hostVersion: string, range: { min: string; maxExclusive?: string | null }): boolean {
  if (compareSemver(hostVersion, range.min) < 0) return false;
  if (range.maxExclusive && compareSemver(hostVersion, range.maxExclusive) >= 0) return false;
  return true;
}

function hasHardwareReviewScope(scope?: string[]): boolean {
  if (!Array.isArray(scope)) return false;
  return scope.includes("native-frontend") && scope.includes("hardware-match");
}

function detectClientPlatform(): "darwin" | "win32" | "linux" | "web" {
  if (typeof window === "undefined") return "web";
  const hasElectron = Boolean((window as unknown as { electronAPI?: unknown }).electronAPI);
  if (!hasElectron) return "web";
  const ua = typeof navigator !== "undefined" ? navigator.userAgent.toLowerCase() : "";
  if (ua.includes("win")) return "win32";
  if (ua.includes("linux")) return "linux";
  return "darwin";
}

/**
 * Pure client-side local hardware matcher against a generic verified v3 catalog.
 * Ensures device_model and plugin_id_hint NEVER leave the user's device over the network.
 */
export function matchHardwareCandidatesLocally(
  catalog: V3CatalogResponseDto,
  deviceModel: string,
  pluginIdHint: string | null,
  platform: "darwin" | "win32" | "linux" | "web",
  online: boolean,
): HardwareMatchCandidateDto[] {
  if (!catalog.verified || !catalog.index) return [];
  const hostNativeApi = catalog.host_native_api || "1.0.0";
  const hostLuminaVersion = catalog.host_lumina_version || "2.0.1";
  const installed = catalog.installed ?? {};
  const effectiveRevocations = catalog.effective_revocations ?? {};
  const candidates: HardwareMatchCandidateDto[] = [];

  for (const mod of catalog.index.modules ?? []) {
    const inst = installed[mod.moduleId];
    const instIsRegistry = Boolean(inst && inst.source === "registry");
    let matchedInstalled = false;

    if (instIsRegistry && inst && inst.intact) {
      const regVer = mod.versions.find((v) => v.version === inst.version);
      if (
        regVer
        && regVer.sha256 === inst.package_sha256
        && regVer.manifestSha256 === inst.manifest_sha256
        && regVer.hardwareMatch?.device_models?.includes(deviceModel)
        && (regVer.platforms ?? []).includes(platform)
        && versionInRange(hostNativeApi, regVer.nativeApi)
        && versionInRange(hostLuminaVersion, regVer.luminaVersion)
        && hasHardwareReviewScope(regVer.reviewScope)
        && (regVer.requiredCapabilities ?? []).every((c) => SUPPORTED_CAPS.has(c))
      ) {
        const ledgerRev = effectiveRevocations[`${mod.moduleId}@${inst.version}`];
        const effState = ledgerRev ? "blocked" : regVer.state;
        const effReason = ledgerRev?.reasonCode ?? regVer.revocation?.reasonCode ?? null;
        const effSeverity = ledgerRev?.severity ?? regVer.revocation?.severity ?? null;
        const policy = evaluateWorkshopVersionPolicy({
          state: effState,
          revocationReasonCode: effReason,
          revocationSeverity: effSeverity,
          operation: "auto_recommend",
          installedIntact: inst.intact,
        });
        if (policy.allowed) {
          matchedInstalled = true;
          candidates.push({
            module_id: mod.moduleId,
            publisher: mod.publisher,
            name: mod.name,
            summary: mod.summary,
            version: inst.version,
            installed: true,
            installed_version: inst.version,
            enabled: inst.enabled,
            update_required: false,
            same_context_code_warning: true,
            required_capabilities: regVer.requiredCapabilities ?? [],
            device_hint_match: pluginIdHint === mod.moduleId,
            action: inst.enabled ? "connect" : "enable_and_connect",
            last_verified_at: catalog.last_verified_at,
          });
        }
      }
    }

    if (matchedInstalled) continue;

    const eligible = mod.versions.filter((ver) => {
      if (!ver.hardwareMatch?.device_models?.includes(deviceModel)) return false;
      if (!(ver.platforms ?? []).includes(platform)) return false;
      if (!versionInRange(hostNativeApi, ver.nativeApi)) return false;
      if (!versionInRange(hostLuminaVersion, ver.luminaVersion)) return false;
      if (!hasHardwareReviewScope(ver.reviewScope)) return false;
      if (!(ver.requiredCapabilities ?? []).every((c) => SUPPORTED_CAPS.has(c))) return false;
      const ledgerRev = effectiveRevocations[`${mod.moduleId}@${ver.version}`];
      if (ledgerRev) return false;
      const policy = evaluateWorkshopVersionPolicy({
        state: ver.state,
        revocationReasonCode: ver.revocation?.reasonCode ?? null,
        revocationSeverity: ver.revocation?.severity ?? null,
        operation: "auto_recommend",
        installedIntact: true,
      });
      return policy.allowed;
    });

    if (eligible.length === 0) continue;
    eligible.sort((a, b) => compareSemver(b.version, a.version));
    const best = eligible[0];

    let updateRequired = false;
    if (instIsRegistry && inst) {
      const cmp = compareSemver(best.version, inst.version);
      // Never recommend a downgrade (even when installed copy is damaged/intact=false).
      if (cmp < 0) continue;
      if (cmp === 0 && inst.intact) continue;
      updateRequired = cmp > 0;
    }

    const action: HardwareMatchCandidateDto["action"] = !online
      ? "offline_install_later"
      : updateRequired
        ? "update_and_connect"
        : "install_and_connect";

    candidates.push({
      module_id: mod.moduleId,
      publisher: mod.publisher,
      name: mod.name,
      summary: mod.summary,
      version: best.version,
      installed: instIsRegistry,
      installed_version: instIsRegistry && inst ? inst.version : null,
      enabled: instIsRegistry && inst ? inst.enabled : false,
      update_required: updateRequired,
      same_context_code_warning: true,
      required_capabilities: best.requiredCapabilities ?? [],
      device_hint_match: pluginIdHint === mod.moduleId,
      action,
      last_verified_at: catalog.last_verified_at,
    });
  }

  return candidates.sort((a, b) => a.module_id.localeCompare(b.module_id));
}

function candidateActionLabel(
  action: HardwareMatchCandidateDto["action"],
  isZh: boolean,
): string {
  switch (action) {
    case "connect":
      return isZh ? "直接连接" : "Connect";
    case "enable_and_connect":
      return isZh ? "启用并连接" : "Enable & Connect";
    case "update_and_connect":
      return isZh ? "更新后连接" : "Update & Connect";
    case "offline_install_later":
      return isZh ? "联网后安装" : "Install when online";
    default:
      return isZh ? "安装并连接" : "Install & Connect";
  }
}

export interface CandidateSelectionResult {
  clearProbe?: boolean;
  message?: string;
}

export interface DirectConnectResult {
  message?: string;
  error?: string;
}

export type SerialPluginChoice = Pick<HardwareMatchCandidateDto, "module_id" | "version"> & {
  action?: HardwareMatchCandidateDto["action"];
};

interface HardwareConnectBarProps {
  onSelectDirect?: (plugin: SerialPluginChoice) => Promise<CandidateSelectionResult>;
  language: "zh" | "en";
  onDirectConnect?: () => Promise<DirectConnectResult | void> | DirectConnectResult | void;
  onSelectCandidate?: (
    candidate: HardwareMatchCandidateDto,
    probe: Extract<HelloProbeOutcome, { status: "identified" }>,
  ) => Promise<CandidateSelectionResult | void> | CandidateSelectionResult | void;
}

export const HardwareConnectBar: React.FC<HardwareConnectBarProps> = ({
  language,
  onDirectConnect,
  onSelectDirect,
  onSelectCandidate,
}) => {
  const isZh = language === "zh";
  const { t } = useI18n();
  const [installed, setInstalled] = useState<(SerialPluginChoice & { label: string })[]>([]);
  const [selecting, setSelecting] = useState(false);
  const [transport, setTransport] = useState<SerialTransportKind>("unavailable");
  const [transportError, setTransportError] = useState<SerialErrorCode | null>(null);
  const [probing, setProbing] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [handoffInProgress, setHandoffInProgress] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [probeResult, setProbeResult] = useState<Extract<HelloProbeOutcome, { status: "identified" }> | null>(null);
  const [candidates, setCandidates] = useState<HardwareMatchCandidateDto[]>([]);
  const [lastVerifiedAt, setLastVerifiedAt] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const sessionEpochRef = useRef(0);
  const handoffInFlightRef = useRef(false);
  const releasingRef = useRef(false);

  const catalogAbortRef = useRef<AbortController | null>(null);
  const activeProbeRef = useRef<Extract<HelloProbeOutcome, { status: "identified" }> | null>(null);

  useEffect(() => {
    activeProbeRef.current = probeResult;
  }, [probeResult]);

  useEffect(() => {
    mountedRef.current = true;
    let active = true;
    void workshopSerialCoordinator.detectTransport().then((res) => {
      if (!active) return;
      setTransport(res.transport);
      setTransportError(res.error ?? null);
    });
    return () => {
      active = false;
      mountedRef.current = false;
      sessionEpochRef.current += 1;
      catalogAbortRef.current?.abort();
      catalogAbortRef.current = null;
      const pendingProbe = activeProbeRef.current;
      activeProbeRef.current = null;
      if (pendingProbe) {
        void pendingProbe.release().catch(() => {});
      }
      handoffInFlightRef.current = false;
      releasingRef.current = false;
    };
  }, []);

  const chooseDirect = async (plugin?: SerialPluginChoice) => {
    const selectEpoch = ++sessionEpochRef.current;
    setSelecting(true);
    setStatusMessage(null);
    setInstalled([]);
    try {
      if (plugin) {
        const res = await onSelectDirect?.(plugin);
        if (!mountedRef.current || sessionEpochRef.current !== selectEpoch) return;
        if (res?.message) setStatusMessage(res.message);
        return;
      }
      const response = await fetch("/api/workshop/v1/v3/catalog");
      if (!mountedRef.current || sessionEpochRef.current !== selectEpoch) return;
      if (!response.ok) throw new Error(String(response.status));
      const catalog = await response.json() as V3CatalogResponseDto;
      if (!mountedRef.current || sessionEpochRef.current !== selectEpoch) return;
      const choices = Object.values(catalog.installed).flatMap((inst) => {
        if (inst.source !== "registry") return [];
        const verified = verifyInstalledModule(catalog, inst.module_id, inst.version);
        if (!verified.ok || !verified.requiredCapabilities?.includes("serial")) return [];
        const mod = catalog.index?.modules.find((item) => item.moduleId === inst.module_id);
        const name = mod?.name?.[isZh ? "zh-CN" : "en-US"] || inst.module_id;
        return [{ module_id: inst.module_id, version: inst.version, label: `${name} v${inst.version}` }];
      });
      setInstalled(choices);
      if (!choices.length) setStatusMessage(t("workshop.serial.empty"));
    } catch (err) {
      if (!mountedRef.current || sessionEpochRef.current !== selectEpoch) return;
      setStatusMessage(
        plugin && err instanceof Error && err.message
          ? err.message
          : t("workshop.serial.unavailable"),
      );
    } finally {
      if (mountedRef.current && sessionEpochRef.current === selectEpoch) {
        setSelecting(false);
      }
    }
  };

  function handleSelectInstalled(plugin: SerialPluginChoice) {
    return () => {
      void chooseDirect(plugin);
    };
  }

  const handleReleaseCurrent = useCallback(async () => {
    if (!probeResult || releasingRef.current) return;
    const releaseEpoch = ++sessionEpochRef.current;
    catalogAbortRef.current?.abort();
    catalogAbortRef.current = null;
    setProbing(false);
    releasingRef.current = true;
    setReleasing(true);
    handoffInFlightRef.current = false;
    setHandoffInProgress(false);
    const released = await probeResult.release().then(() => true, () => false);
    if (!mountedRef.current || sessionEpochRef.current !== releaseEpoch) return;
    releasingRef.current = false;
    setReleasing(false);
    activeProbeRef.current = null;
    setProbeResult(null);
    setCandidates([]);
    setStatusMessage(released
      ? t("workshop.serial.released")
      : t("workshop.serial.releaseFailed"));
  }, [probeResult, t]);

  const handleIdentify = useCallback(async () => {
    if (probing || releasingRef.current) return;
    if (probeResult) {
      // Do NOT await release() before requestPort() on Web Serial (would lose transient user activation).
      // Ask user to end the active session explicitly first.
      setStatusMessage(
        isZh
          ? "请先点击「结束当前连接」后再重新选择串口。"
          : "Please end the current session before selecting a new serial port.",
      );
      return;
    }
    setInstalled([]);
    setProbing(true);
    const identifyEpoch = ++sessionEpochRef.current;
    handoffInFlightRef.current = false;
    setHandoffInProgress(false);
    releasingRef.current = false;
    setReleasing(false);
    setCandidates([]);
    setStatusMessage(null);
    try {
      // Invoke serial port selection directly in the user click gesture
      // without awaiting any catalog network request first!
      const outcome = await workshopSerialCoordinator.identifyHardwareOnDemand();
      if (!mountedRef.current || sessionEpochRef.current !== identifyEpoch) {
        if (outcome.status === "identified") {
          await outcome.release().catch(() => {});
        }
        return;
      }
      if (outcome.status === "cancelled") {
        setStatusMessage(isZh ? "已取消串口选择。" : "Serial port selection cancelled.");
        return;
      }
      if (outcome.status === "error") {
        if (outcome.error === "serial_close_failed" || outcome.error === "port_faulted_worker_stuck") {
          setStatusMessage(t("workshop.serial.releaseFailed"));
          return;
        }
        if (outcome.error === "serial_no_ports") {
          setStatusMessage(
            isZh
              ? "未检测到可用串口设备（serial_no_ports），请先接入测色硬件并检查 USB 线缆或系统驱动后重试。"
              : "No serial devices detected (serial_no_ports). Connect your colorimeter and check the USB cable or driver, then retry.",
          );
          return;
        }
        if (outcome.error === "serial_all_ports_busy") {
          setStatusMessage(
            isZh
              ? "当前检测到的串口均已被占用（serial_all_ports_busy），请先释放占用中的串口后重试。"
              : "All detected serial ports are currently busy (serial_all_ports_busy). Release an occupied port and retry.",
          );
          return;
        }
        setStatusMessage(
          isZh
            ? `串口连接失败（${outcome.error}），可改用手动选择插件。`
            : `Serial connection failed (${outcome.error}). You can select a plugin manually.`,
        );
        return;
      }
      if (outcome.status === "unidentified") {
        setStatusMessage(
          isZh
            ? "未收到公开识别回应（可能为旧固件或非探测设备），请直接手动选择对应插件。"
            : "No public identification response received. Select the matching plugin manually.",
        );
        return;
      }

      setProbeResult(outcome);
      activeProbeRef.current = outcome;
      // Download generic verified v3 catalog and match device_model locally on device
      // (NEVER transmit device_model or plugin_id_hint to a remote endpoint).
      catalogAbortRef.current?.abort();
      const controller = new AbortController();
      catalogAbortRef.current = controller;
      const response = await fetch("/api/workshop/v1/v3/catalog", {
        method: "GET",
        signal: controller.signal,
      });
      if (!mountedRef.current || sessionEpochRef.current !== identifyEpoch) {
        await outcome.release().catch(() => {});
        return;
      }
      if (!response.ok) {
        setStatusMessage(
          isZh
            ? `已识别型号 ${outcome.identity.deviceModel}，但暂无法读取本地签名目录。`
            : `Identified ${outcome.identity.deviceModel}, but the verified catalog is unavailable.`,
        );
        return;
      }
      const catalog = (await response.json()) as V3CatalogResponseDto;
      if (!mountedRef.current || sessionEpochRef.current !== identifyEpoch) {
        await outcome.release().catch(() => {});
        return;
      }
      const platform = detectClientPlatform();
      const online = typeof navigator === "undefined" ? true : navigator.onLine !== false;
      const list = matchHardwareCandidatesLocally(
        catalog,
        outcome.identity.deviceModel,
        outcome.identity.pluginIdHint,
        platform,
        online,
      );
      setCandidates(list);
      setLastVerifiedAt(catalog.last_verified_at ?? null);
      if (list.length === 0) {
        const released = await outcome.release().then(() => true, () => false);
        if (!mountedRef.current || sessionEpochRef.current !== identifyEpoch) return;
        activeProbeRef.current = null;
        setProbeResult(null);
        if (!released) {
          setStatusMessage(t("workshop.serial.releaseFailed"));
          return;
        }
        setStatusMessage(
          isZh
            ? `已识别设备型号 ${outcome.identity.deviceModel}，目录中暂无匹配插件，请手动选择。`
            : `Identified ${outcome.identity.deviceModel}. No matching plugin in catalog; choose manually.`,
        );
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setStatusMessage(err instanceof Error ? err.message : t("workshop.serial.unavailable"));
    } finally {
      if (mountedRef.current && sessionEpochRef.current === identifyEpoch) {
        setProbing(false);
      }
    }
  }, [isZh, probeResult, probing, t]);

  const unavailableHint =
    transportError === "serial_binding_missing"
      ? isZh
        ? "桌面串口组件未加载，可修复安装或改用支持 Web Serial 的浏览器。"
        : "Desktop serial component is not loaded. Repair installation or use a Web Serial browser."
      : isZh
        ? "当前环境不支持串口访问（需要安全上下文与 Web Serial 或桌面端）。"
        : "Serial access is unavailable in this environment.";

  const identifyLabel = probing
    ? isZh ? "正在识别…" : "Identifying…"
    : isZh ? "连接 / 识别测色硬件" : "Connect / Identify Colorimeter";

  return (
    <section
      aria-label={isZh ? "测色硬件连接" : "Colorimeter Hardware Connection"}
      className="rounded-[10px] bg-[var(--surface-well)] p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs text-[var(--text-secondary)]">
          {transport === "unavailable"
            ? unavailableHint
            : isZh
              ? "仅选择空闲测色设备，勿选正在打印的设备、烧录器或控制台。"
              : "Select only an idle colorimeter. Do not select an active printer, programmer, or console."}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {probeResult ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={releasing}
              onClick={() => void handleReleaseCurrent()}
              label={isZh ? "结束当前连接" : "End Current Session"}
            />
          ) : null}
          <Button
            variant="primary"
            size="sm"
            disabled={transport === "unavailable" || probing || releasing || selecting || Boolean(probeResult)}
            onClick={() => void handleIdentify()}
            label={identifyLabel}
          />
          {onSelectDirect ? (
            <Button
              size="sm"
              loading={selecting}
              disabled={transport === "unavailable" || probing || releasing || Boolean(probeResult)}
              onClick={() => void chooseDirect()}
              label={t("workshop.serial.choose")}
            />
          ) : null}
          {onDirectConnect ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={transport === "unavailable" || probing || releasing || selecting || Boolean(probeResult)}
              onClick={() => {
                void Promise.resolve(onDirectConnect())
                  .then((res) => {
                    if (!mountedRef.current) return;
                    if (res && typeof res === "object") {
                      if (res.error) {
                        setStatusMessage(res.error);
                      } else if (res.message) {
                        setStatusMessage(res.message);
                      }
                    }
                  })
                  .catch((err) => {
                    if (!mountedRef.current) return;
                    setStatusMessage(
                      err instanceof Error
                        ? err.message
                        : isZh
                          ? "串口直连失败，请重试。"
                          : "Direct serial connection failed.",
                    );
                  });
              }}
              label={isZh ? "已知插件，直接连接" : "Known plugin, connect directly"}
            />
          ) : null}
        </div>
      </div>

      {installed.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-2">
          {installed.map((plugin) => (
            <Button
              key={plugin.module_id}
              size="sm"
              label={plugin.label}
              onClick={handleSelectInstalled(plugin)}
            />
          ))}
        </div>
      )}
      {statusMessage ? (
        <p className="mt-2 text-xs text-[var(--text-secondary)]" role="status">
          {statusMessage}
        </p>
      ) : null}

      {probeResult && candidates.length > 0 ? (
        <div className="mt-3 space-y-2">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span>
              {isZh
                ? `设备型号：${probeResult.identity.deviceModel}`
                : `Device model: ${probeResult.identity.deviceModel}`}
            </span>
            {lastVerifiedAt ? (
              <span>
                {isZh ? `上次核验：${lastVerifiedAt}` : `Last verified: ${lastVerifiedAt}`}
              </span>
            ) : null}
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            {candidates.map((item) => {
              const handleSelect = () => {
                if (!onSelectCandidate || handoffInFlightRef.current || releasingRef.current || !probeResult) return;
                const currentProbe = probeResult;
                const handoffEpoch = ++sessionEpochRef.current;
                handoffInFlightRef.current = true;
                setHandoffInProgress(true);
                void Promise.resolve(onSelectCandidate(item, currentProbe))
                  .then((res) => {
                    if (!mountedRef.current || sessionEpochRef.current !== handoffEpoch) {
                      return;
                    }
                    handoffInFlightRef.current = false;
                    setHandoffInProgress(false);
                    if (!res || res.clearProbe !== false) {
                      setProbeResult(null);
                      setCandidates([]);
                    }
                    if (res?.message) {
                      setStatusMessage(res.message);
                    }
                  })
                  .catch(async (err: unknown) => {
                    if (!mountedRef.current || sessionEpochRef.current !== handoffEpoch) {
                      return;
                    }
                    handoffInFlightRef.current = false;
                    setHandoffInProgress(false);
                    try {
                      await currentProbe.release();
                    } catch {
                      err = new Error(t("workshop.serial.releaseFailed"));
                    }
                    if (!mountedRef.current || sessionEpochRef.current !== handoffEpoch) {
                      return;
                    }
                    setProbeResult(null);
                    setCandidates([]);
                    setStatusMessage(
                      err instanceof Error
                        ? err.message
                        : isZh
                          ? "插件连接或校验失败，已中止串口移交。"
                          : "Plugin verification or handoff failed; serial lease aborted.",
                    );
                  });
              };
              return (
                <div
                  key={item.module_id}
                  className="rounded-[10px] border border-[var(--surface-card-outline)] bg-[var(--surface-card)] p-3"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="text-sm font-semibold text-[var(--text-primary)]">
                        {isZh ? item.name["zh-CN"] : item.name["en-US"]}
                      </div>
                      <div className="text-xs text-[var(--text-secondary)]">
                        {`${item.publisher} · v${item.version}`}
                      </div>
                    </div>
                    {item.device_hint_match ? (
                      <span className="rounded px-1.5 py-0.5 text-[11px] bg-[var(--surface-well)] text-[var(--text-secondary)]">
                        {isZh ? "设备标注" : "Device hint"}
                      </span>
                    ) : null}
                  </div>
                  <p className="mt-1.5 text-xs text-[var(--text-secondary)]">
                    {isZh
                      ? "该插件在同上下文运行本地代码，安装/连接前请确认发布者与版本。"
                      : "This plugin runs native same-context code. Verify publisher and version before connecting."}
                  </p>
                  <div className="mt-2 flex items-center justify-end gap-2">
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={item.action === "offline_install_later" || handoffInProgress || releasing}
                      onClick={handleSelect}
                      label={candidateActionLabel(item.action, isZh)}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}
    </section>
  );
};
