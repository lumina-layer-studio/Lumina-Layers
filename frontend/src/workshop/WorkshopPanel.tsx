import { nativeFileInput } from "../integrations/electron";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentType,
} from "react";

import {
  workshopApi,
  workshopBackendFailure as workshopRequestFailure,
  workshopBackendApi,
  type ArchiveProgressListener,
  type InstalledWorkshopModule,
  type InstalledWorkshopVersion,
  type WorkshopArchiveInstallProgress,
  type WorkshopBackendApi,
  type WorkshopBackendProgress,
  type WorkshopBackendStatus,
  type WorkshopCatalog,
  type WorkshopCatalogModule,
  type WorkshopCatalogVersion,
  type WorkshopDownloadPreferences,
  type WorkshopPermission,
  type WorkshopManagerApi,
  type WorkshopMutation,
  type WorkshopUninstallReport,
} from "../api/workshop";
import {
  BackendSetupError,
  authorizeAndPrepare,
  backendNeedsSetup,
} from "./backend/backendSetup";
import {
  BackendSetupDialog,
  type BackendSetupPhase,
} from "./backend/BackendSetupDialog";
import { backendActionErrorKey } from "./backend/backendErrors";
import { BackendStatusRow } from "./backend/BackendStatusRow";
import { StorageOverview } from "./backend/StorageOverview";
import { UninstallReportDialog } from "./backend/UninstallReportDialog";
import { DownloadProgressDetails } from "./DownloadProgressDetails";
import {
  HardwareConnectBar,
  detectClientPlatform,
  verifyV3ModuleBeforeHandoff,
  type CandidateSelectionResult,
  type SerialPluginChoice,
} from "./v3/HardwareConnectBar";
import { V3PluginErrorBoundary } from "./v3/V3PluginErrorBoundary";
import { ensureWorkshopV3Bootstrapped } from "./v3/bootstrap";
import { workshopV3Runtime } from "./v3/loader";
import { workshopV3Registry } from "./v3/registry";
import { useMaterialTabs } from "./v3/useMaterialTabs";
import { useWorkspaceTabs } from "./v3/useWorkspaceTabs";
import { workshopSerialCoordinator } from "./serial/serialBridge";
import type { DesktopSerialIpcBridge, HelloProbeOutcome } from "./serial/types";
import Button from "../components/ui/Button";
import { retainWorkshopProject } from "../project/workshopRuntime";
import CloseButton from "../components/ui/CloseButton";
import {
  PanelIntro,
  StatusBanner,
  cx,
  resolvePanelSurfaceClass,
  resolveSectionCardClass,
  workstationInputClass,
} from "../components/ui/panelPrimitives";
import { useWorkspaceMode } from "../hooks/useWorkspaceMode";
import { useI18n } from "../i18n/context";
import { useSettingsStore } from "../stores/settingsStore";
import { useWidgetStore } from "../stores/widgetStore";
import ModuleDetails from "./ModuleDetails";
import { MaterialImportDialog } from "./MaterialImportDialog";
import {
  createWorkshopProjectStorage,
  type ManagedWorkshopProjectStorage,
  type WorkshopProjectStorageResult,
} from "./projectStorage";
import {
  WorkshopFrame,
  type WorkshopFrameProps,
} from "./runtime/WorkshopFrame";
import {
  canRunWorkshopInBrowser,
  compareWorkshopSemver,
  isBrowserTrustedWorkshopModule,
  WORKSHOP_RUNTIME_CLOSE_GRACE_MS,
  type WorkshopRuntimeMode,
} from "./runtime/health";
import {
  createSyntheticWorkshopHandlers,
  createWorkshopManagerHandlers,
  createWorkshopUiState,
  type WorkshopMaterialImportConfirmation,
} from "./runtime/handlers";
import {
  type WorkshopAuditStatus,
  useWorkshopStore,
} from "./store";

interface MaterialImportPrompt {
  request: WorkshopMaterialImportConfirmation;
  finish(confirmed: boolean): void;
}

interface PermissionPrompt {
  kind: "staged" | "update";
  added: InstalledWorkshopVersion["permissions"];
  confirm(): void;
}

interface UninstallPrompt {
  module: InstalledWorkshopModule;
  deleteProjects: boolean;
  deleteTaskData: boolean;
  retainModels: boolean;
}

interface BackendSetupState {
  module: InstalledWorkshopModule;
  version: string;
  status: WorkshopBackendStatus;
  phase: BackendSetupPhase;
  progress: WorkshopBackendProgress | null;
  failureCode: string | null;
  failureDetail?: string | null;
  taskId: string | null;
  /** Translation key of a cancel request that did not go through. */
  cancelErrorKey?: string | null;
  cancelling?: boolean;
  proceed(): void;
}

interface BackendSetupAttempt {
  taskId: string | null;
  cancelRequested: boolean;
  cancelRequest: Promise<void> | null;
}

function moduleHasBackend(module: InstalledWorkshopModule): boolean {
  return module.version_details.some((detail) => Boolean(detail.backend));
}

const V3PluginMountHost: React.FC<{ pluginId: string; instanceKey: string }> = ({
  pluginId,
  instanceKey,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [mountError, setMountError] = useState<Error | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    let unmount: (() => void) | undefined;
    try {
      unmount = workshopV3Runtime.mount(pluginId, "workspace.tab", el);
    } catch (err) {
      setMountError(err instanceof Error ? err : new Error(String(err)));
      return;
    }
    return () => {
      try {
        unmount?.();
      } catch {
        // Best-effort cleanup on unmount.
      }
    };
  }, [pluginId, instanceKey]);

  if (mountError) {
    throw mountError;
  }

  return (
    <div
      ref={containerRef}
      className="h-[calc(100vh-18.5rem)] min-h-[24rem] max-h-[56rem] w-full overflow-auto"
    />
  );
};

function moduleDisplayName(
  module: InstalledWorkshopModule,
  version: string,
  language: "zh" | "en",
): string {
  const detail = module.version_details.find((item) => item.version === version);
  if (detail === undefined) {
    return module.module_id;
  }
  return language === "zh" ? detail.name.zh_cn : detail.name.en_us;
}

interface DesktopRuntimeInfo {
  mode: "desktop-secure";
  safeMode: boolean;
}

let defaultStorageResult: WorkshopProjectStorageResult | null = null;

function defaultProjectStorage(): ManagedWorkshopProjectStorage {
  defaultStorageResult ??= createWorkshopProjectStorage();
  return defaultStorageResult.storage;
}

function upsertModule(
  modules: InstalledWorkshopModule[],
  incoming: InstalledWorkshopModule,
): InstalledWorkshopModule[] {
  const next = modules.filter(
    (module) => module.module_id !== incoming.module_id,
  );
  next.push(incoming);
  return next.sort((left, right) =>
    left.module_id.localeCompare(right.module_id),
  );
}

function localized(
  value: { zh_cn: string; en_us: string },
  language: "zh" | "en",
): string {
  return language === "zh" ? value.zh_cn : value.en_us;
}

function moduleVersion(
  module: InstalledWorkshopModule,
  version: string | null,
): InstalledWorkshopVersion | null {
  if (version === null) {
    return null;
  }
  return (
    module.version_details.find(
      (detail) => detail.version === version,
    ) ?? null
  );
}

function newestInstallableVersion(
  module: WorkshopCatalogModule | undefined,
  activeVersion: string | null,
): WorkshopCatalogVersion | null {
  if (module === undefined) {
    return null;
  }
  const clientPlatform = detectClientPlatform();
  const candidates = module.versions
    .filter((version) => version.state === "active")
    .filter((version) => {
      if (version.manifest_version === 3 && version.platforms?.length) {
        return version.platforms.includes(clientPlatform);
      }
      return true;
    })
    .filter((version) => {
      if (activeVersion === null) {
        return true;
      }
      return (
        compareWorkshopSemver(version.version, activeVersion) === 1
      );
    })
    .sort((left, right) =>
      compareWorkshopSemver(right.version, left.version) ?? 0,
    );
  return candidates[0] ?? null;
}

function sourceKey(
  module: InstalledWorkshopModule,
): "official" | "community" | "unreviewed" {
  if (
    isBrowserTrustedWorkshopModule(
      module.source,
      module.official,
    )
  ) {
    return "official";
  }
  return module.source === "registry"
    ? "community"
    : "unreviewed";
}

function moduleAuditStatus(
  module: InstalledWorkshopModule,
  catalog: WorkshopCatalog | null,
  version: string,
): WorkshopAuditStatus {
  const catalogVersion = catalog?.modules
    .find((item) => item.module_id === module.module_id)
    ?.versions.find((item) => item.version === version);
  if (catalogVersion?.state === "deprecated") {
    return "deprecated";
  }
  if (catalogVersion?.state === "active") {
    return "verified";
  }
  if (
    isBrowserTrustedWorkshopModule(
      module.source,
      module.official,
    )
  ) {
    return "official";
  }
  if (module.source === "github" || module.source === "local") {
    return "unreviewed";
  }
  return "unknown";
}

function frameRuntimeMode(
  value:
    | "desktop-secure"
    | "browser-restricted"
    | "unsafe-development",
): WorkshopRuntimeMode {
  if (value === "desktop-secure") {
    return "desktop-secure";
  }
  return value === "unsafe-development"
    ? "browser-unsafe-development"
    : "browser";
}

function canOpenModule(
  module: InstalledWorkshopModule,
  runtimeMode:
    | "desktop-secure"
    | "browser-restricted"
    | "unsafe-development",
): boolean {
  return canRunWorkshopInBrowser(
    module.source,
    module.official,
    frameRuntimeMode(runtimeMode),
  );
}

function permissionTranslationKey(name: string): string {
  return `workshop.manager.permission.${name}`;
}

function ModuleIcon({
  source,
  iconUrl,
}: {
  source: ReturnType<typeof sourceKey>;
  iconUrl: string | null;
}) {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [iconUrl]);

  if (iconUrl && !failed) {
    return (
      <img
        src={iconUrl}
        alt=""
        onError={() => setFailed(true)}
        className="h-14 w-14 rounded-[18px] border border-[color:var(--surface-outline)] object-cover"
      />
    );
  }
  return (
    <div
      aria-hidden="true"
      className={cx(
        "flex h-14 w-14 items-center justify-center rounded-[18px] text-xl font-semibold",
        source === "official"
          ? "bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300"
          : "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
      )}
    >
      ◫
    </div>
  );
}

interface InstalledCardProps {
  module: InstalledWorkshopModule;
  catalogModule: WorkshopCatalogModule | undefined;
  retained: boolean;
  runtimeMode:
    | "desktop-secure"
    | "browser-restricted"
    | "unsafe-development";
  busy: boolean;
  backendApi: WorkshopBackendApi;
  backendRefreshKey: number;
  onOpen(version: string): void;
  onOpenCandidate(): void;
  onDetails(url: string): void;
  onUpdate(version: WorkshopCatalogVersion): void;
  onRollback(): void;
  onToggle(): void;
  onUninstall(): void;
  onRestore(): void;
  onPrepareBackend(version: string, status: WorkshopBackendStatus): void;
}

function InstalledCard({
  module,
  catalogModule,
  retained,
  runtimeMode,
  busy,
  backendApi,
  backendRefreshKey,
  onOpen,
  onOpenCandidate,
  onDetails,
  onUpdate,
  onRollback,
  onToggle,
  onUninstall,
  onRestore,
  onPrepareBackend,
}: InstalledCardProps) {
  const { t, lang } = useI18n();
  const detail =
    moduleVersion(module, module.active_version) ??
    module.version_details.at(-1) ??
    null;
  const source = sourceKey(module);
  const update = newestInstallableVersion(
    catalogModule,
    module.active_version,
  );
  const activeOpenAllowed = canOpenModule(module, runtimeMode);
  const candidateOpenAllowed = canOpenModule(module, runtimeMode);
  const title = detail
    ? localized(detail.name, lang)
    : module.module_id;
  const backendVersion = detail?.backend ? detail.version : null;

  return (
    <article
      className={cx(
        resolveSectionCardClass("standard"),
        "flex min-h-72 flex-col gap-4",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <ModuleIcon source={source} iconUrl={detail?.icon_url ?? module.icon_url} />
        <span className="rounded-full border border-[color:var(--surface-outline)] bg-[color:var(--surface-section-muted)] px-2.5 py-1 text-[11px] font-semibold text-slate-700 dark:text-slate-200">
          {t(`workshop.manager.source.${source}`)}
        </span>
      </div>

      <div className="min-w-0 flex-1">
        <h3 className="text-xl font-semibold tracking-tight text-slate-900 dark:text-slate-50">
          {title}
        </h3>
        {detail ? (
          <p className="mt-2 text-sm leading-6 text-slate-600 dark:text-slate-300">
            {localized(detail.description, lang)}
          </p>
        ) : null}
        <div className="mt-3 flex flex-wrap gap-2 text-xs text-slate-500 dark:text-slate-400">
          <span>
            {module.enabled
              ? t("workshop.manager.enabled")
              : t("workshop.manager.disabled")}
          </span>
          {module.active_version ? (
            <span>
              {t("workshop.manager.currentVersion").replace(
                "{version}",
                module.active_version,
              )}
            </span>
          ) : null}
          {module.candidate_version ? (
            <span>
              {t("workshop.manager.candidateVersion").replace(
                "{version}",
                module.candidate_version,
              )}
            </span>
          ) : null}
          {update ? (
            <span>
              {t("workshop.manager.updateAvailable").replace(
                "{version}",
                update.version,
              )}
            </span>
          ) : null}
        </div>
        {retained ? (
          <p className="mt-3 text-xs font-medium text-slate-600 dark:text-slate-300">
            {t("workshop.manager.projectsRetained")}
          </p>
        ) : null}
        {module.official_uninstalled ? (
          <StatusBanner tone="info" className="mt-3">
            {t("workshop.manager.officialUninstalled")}
          </StatusBanner>
        ) : null}
        {backendVersion !== null && !module.official_uninstalled ? (
          <BackendStatusRow
            moduleId={module.module_id}
            version={backendVersion}
            api={backendApi}
            refreshKey={backendRefreshKey}
            onPrepare={(status) => onPrepareBackend(backendVersion, status)}
          />
        ) : null}
      </div>

      {module.official_uninstalled ? (
        <Button
          label={t("workshop.manager.restoreSeed")}
          onClick={onRestore}
          loading={busy}
          className="w-full"
        />
      ) : (
        <div className="flex flex-wrap gap-2">
          {module.active_version ? (
            <Button
              label={
                activeOpenAllowed
                  ? t("workshop.manager.open")
                  : t("workshop.manager.desktopOnly")
              }
              onClick={() => onOpen(module.active_version as string)}
              disabled={!module.enabled || !activeOpenAllowed}
              className="flex-1"
            />
          ) : null}
          {module.candidate_version ? (
            <Button
              label={
                candidateOpenAllowed
                  ? t("workshop.manager.reviewCandidate")
                  : t("workshop.manager.desktopOnly")
              }
              onClick={onOpenCandidate}
              disabled={!module.enabled || !candidateOpenAllowed}
              variant="secondary"
              className="flex-1"
            />
          ) : null}
          {detail ? (
            <Button
              label={t("workshop.manager.details")}
              variant="secondary"
              onClick={() => onDetails(detail.details_url)}
            />
          ) : null}
          {update ? (
            <Button
              label={t("workshop.manager.update")}
              variant="secondary"
              onClick={() => onUpdate(update)}
              loading={busy}
            />
          ) : null}
          {module.previous_version ? (
            <Button
              label={t("workshop.manager.rollback")}
              variant="secondary"
              onClick={onRollback}
              loading={busy}
            />
          ) : null}
          {module.active_version ? (
            <Button
              label={t(
                module.enabled
                  ? "workshop.manager.disable"
                  : "workshop.manager.enable",
              )}
              variant="secondary"
              onClick={onToggle}
              loading={busy}
            />
          ) : null}
          <Button
            label={t("workshop.manager.uninstall")}
            variant="secondary"
            onClick={onUninstall}
            disabled={busy}
            tone="danger"
          />
        </div>
      )}
    </article>
  );
}

export interface WorkshopPanelProps {
  api?: WorkshopManagerApi;
  backendApi?: WorkshopBackendApi;
  projectStorage?: ManagedWorkshopProjectStorage;
  runtimeMode?:
    | "desktop-secure"
    | "browser-restricted"
    | "unsafe-development";
  FrameComponent?: ComponentType<WorkshopFrameProps>;
}

export function WorkshopPanel({
  api = workshopApi,
  backendApi = workshopBackendApi,
  projectStorage = defaultProjectStorage(),
  runtimeMode: runtimeModeOverride,
  FrameComponent = WorkshopFrame,
}: WorkshopPanelProps) {
  const { t } = useI18n();
  const workspaceTabs = useWorkspaceTabs();
  const materialTabs = useMaterialTabs();
  const [activeV3PluginId, setActiveV3PluginId] = useState<string | null>(null);
  const [activeV3InstanceKey, setActiveV3InstanceKey] = useState<string | null>(null);
  const [hardwarePanelOpen, setHardwarePanelOpen] = useState(false);

  useEffect(() => {
    void ensureWorkshopV3Bootstrapped();
  }, []);

  useEffect(() => {
    if (!import.meta.env.DEV) return;
    const timer = window.setInterval(() => {
      for (const inst of workshopV3Runtime.listActiveInstances()) {
        if (inst.manifest.source === "local-dev") {
          void workshopV3Runtime.checkLocalDevReload(inst.manifest).catch(() => {});
        }
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, []);

  const desktopSerialOwnerIdsRef = useRef<Map<string, string>>(new Map());
  const moduleInstanceKeyRef = useRef<Map<string, string>>(new Map());
  const panelMountedRef = useRef(true);
  const activeV3InstanceKeyRef = useRef<string | null>(null);
  const directConnectEpochRef = useRef(0);
  const pendingDirectLeaseRef = useRef<import("./serial/types").SerialLeaseHandle | null>(null);

  useEffect(() => {
    activeV3InstanceKeyRef.current = activeV3InstanceKey;
  }, [activeV3InstanceKey]);

  useEffect(() => {
    panelMountedRef.current = true;
    return () => {
      panelMountedRef.current = false;
      directConnectEpochRef.current += 1;
      const pendingLease = pendingDirectLeaseRef.current;
      pendingDirectLeaseRef.current = null;
      if (pendingLease) {
        void pendingLease.close().catch(() => {});
      }
    };
  }, []);

  const revokeDesktopSerialOwner = useCallback(async (ownerId: string | null | undefined) => {
    if (!ownerId) return;
    await workshopSerialCoordinator.releaseOwner(ownerId).catch(() => {});
    const desktopSerial = (
      window as unknown as {
        electronAPI?: {
          serial?: DesktopSerialIpcBridge & {
            revokePluginOwner?: (ownerInstanceId: string) => Promise<unknown> | unknown;
          };
        };
      }
    ).electronAPI?.serial;
    if (desktopSerial && typeof desktopSerial.revokePluginOwner === "function") {
      await Promise.resolve(desktopSerial.revokePluginOwner(ownerId)).catch(() => {});
    }
  }, []);

  const revokeV3ModuleRuntime = useCallback(
    async (moduleId: string) => {
      const active = workshopV3Runtime.getActiveInstance(moduleId);
      const trackedKey = moduleInstanceKeyRef.current.get(moduleId) ?? active?.instanceKey ?? null;
      const boundOwnerId = trackedKey
        ? desktopSerialOwnerIdsRef.current.get(trackedKey) ?? trackedKey
        : null;
      if (trackedKey) {
        desktopSerialOwnerIdsRef.current.delete(trackedKey);
      }
      moduleInstanceKeyRef.current.delete(moduleId);
      directConnectEpochRef.current += 1;
      setActiveV3PluginId((cur) => (cur === moduleId ? null : cur));
      setActiveV3InstanceKey((cur) => (trackedKey && cur === trackedKey ? null : cur));
      await workshopV3Runtime.dispose(moduleId);
      await revokeDesktopSerialOwner(boundOwnerId);
    },
    [revokeDesktopSerialOwner],
  );

  const registerDesktopSerialOwnerIfPresent = useCallback(
    async (
      instanceKey: string,
      moduleId: string,
      version: string,
      capabilities: string[],
    ): Promise<string> => {
      const prevInstanceKey = moduleInstanceKeyRef.current.get(moduleId);
      if (prevInstanceKey && prevInstanceKey !== instanceKey) {
        const prevOwner = desktopSerialOwnerIdsRef.current.get(prevInstanceKey);
        desktopSerialOwnerIdsRef.current.delete(prevInstanceKey);
        await revokeDesktopSerialOwner(prevOwner);
      }
      moduleInstanceKeyRef.current.set(moduleId, instanceKey);

      const desktopSerial = (
        window as unknown as { electronAPI?: { serial?: DesktopSerialIpcBridge } }
      ).electronAPI?.serial;
      if (desktopSerial && typeof desktopSerial.registerPluginOwner === "function") {
        const existingBound = desktopSerialOwnerIdsRef.current.get(instanceKey);
        if (existingBound) {
          workshopV3Runtime.bindDesktopSerialOwner(moduleId, existingBound);
          return existingBound;
        }
        const res = await desktopSerial.registerPluginOwner({
          ownerInstanceId: instanceKey,
          moduleId,
          version,
          capabilities,
        });
        if (!res.ok) {
          throw new Error(res.error || "serial_owner_unauthorized");
        }
        const boundOwnerId = res.ownerInstanceId || instanceKey;
        desktopSerialOwnerIdsRef.current.set(instanceKey, boundOwnerId);
        workshopV3Runtime.bindDesktopSerialOwner(moduleId, boundOwnerId);
        return boundOwnerId;
      }
      return instanceKey;
    },
    [revokeDesktopSerialOwner],
  );

  const handleDisposeActiveV3Plugin = useCallback(async () => {
    if (!activeV3PluginId) return;
    await revokeV3ModuleRuntime(activeV3PluginId);
  }, [activeV3PluginId, revokeV3ModuleRuntime]);

  const handleDisposeV3Click = useCallback(() => {
    void handleDisposeActiveV3Plugin();
  }, [handleDisposeActiveV3Plugin]);

  const handleSelectHardwareCandidate = useCallback(
    async (
      candidate: SerialPluginChoice,
      probe?: Extract<HelloProbeOutcome, { status: "identified" }>,
    ): Promise<CandidateSelectionResult> => {
      const isZh = useSettingsStore.getState().language === "zh";

      const installing = candidate.action === "install_and_connect" || candidate.action === "update_and_connect";
      if (installing) {
        await probe?.release();
        await api.installRegistry(candidate.module_id, candidate.version);
        await api.activateModule?.(candidate.module_id, candidate.version);
      } else if (candidate.action === "enable_and_connect") {
        await api.setModuleEnabled(candidate.module_id, true);
      }

      const active = installing ? null : workshopV3Runtime.getActiveInstance(candidate.module_id);
      const verified = await verifyV3ModuleBeforeHandoff(
        candidate.module_id,
        candidate.version,
        active?.manifest.version,
      );
      if (!verified.ok) {
        await revokeV3ModuleRuntime(candidate.module_id);
        await probe?.release();
        throw new Error(
          isZh
            ? `插件状态检查失败（${verified.reason || "unavailable"}），已卸载实例并中止移交。`
            : `Plugin state check failed (${verified.reason || "unavailable"}); disposed instance and aborted handoff.`,
        );
      }

      const capabilities = verified.requiredCapabilities ?? [];
      if (!capabilities.includes("serial")) throw new Error("serial_capability_not_declared");
      await ensureWorkshopV3Bootstrapped();
      const instanceKey = active?.instanceKey ?? await workshopV3Runtime.activate({
        manifestVersion: 3,
        id: candidate.module_id,
        version: candidate.version,
        entry: verified.entry ?? "index.js",
        nativeApi: verified.nativeApi ?? { min: "1.0.0", maxExclusive: "2.0.0" },
        requiredCapabilities: capabilities,
        source: "registry",
      });
      const boundOwnerId = await registerDesktopSerialOwnerIfPresent(
        instanceKey, candidate.module_id, candidate.version, capabilities,
      );
      if (probe && !installing) {
        const lease = await probe.handoffTo(boundOwnerId);
        await workshopV3Runtime.attachSerialLease(candidate.module_id, lease);
      }
      directConnectEpochRef.current += 1;
      activeV3InstanceKeyRef.current = instanceKey;
      setActiveV3PluginId(candidate.module_id);
      setActiveV3InstanceKey(instanceKey);
      if (!probe) return {};
      if (installing) {
        return {
          clearProbe: true,
          message: isZh
            ? `已安装并激活 ${candidate.module_id} v${candidate.version}，请点击「已知插件，直接连接」重新选择串口。`
            : `Installed & activated ${candidate.module_id} v${candidate.version}. Click Direct Connect to select the serial port.`,
        };
      }
      return {
        clearProbe: true,
        message: isZh
          ? `已将串口连接移交给 ${candidate.module_id} v${candidate.version}。`
          : `Handed off serial connection to ${candidate.module_id} v${candidate.version}.`,
      };
    },
    [api, registerDesktopSerialOwnerIfPresent, revokeV3ModuleRuntime],
  );

  const handleDirectConnectHardware = useCallback(async () => {
    const isZh = useSettingsStore.getState().language === "zh";
    const active = activeV3PluginId ? workshopV3Runtime.getActiveInstance(activeV3PluginId) : null;
    if (!active || active.instanceKey !== activeV3InstanceKey) {
      return {
        error: isZh
          ? "当前插件实例未就绪，请重新激活插件后再试。"
          : "Active plugin instance is not ready. Re-activate the plugin and try again.",
      };
    }
    const targetPluginId = active.manifest.id;
    const targetVersion = active.manifest.version;
    const targetInstanceKey = active.instanceKey;
    const connectEpoch = ++directConnectEpochRef.current;
    // Web Serial requires requestPort() inside this click gesture before any await.
    // Re-verify live revocation/enable state right after port selection, before attachSerialLease.
    const boundOwnerId = desktopSerialOwnerIdsRef.current.get(targetInstanceKey) ?? targetInstanceKey;
    const conn = await workshopSerialCoordinator.connectDirect(boundOwnerId);
    if (conn.status === "connected") {
      const isStale = () =>
        !panelMountedRef.current
        || directConnectEpochRef.current !== connectEpoch
        || activeV3InstanceKeyRef.current !== targetInstanceKey;
      pendingDirectLeaseRef.current = conn.lease;
      let attached = false;
      try {
        if (isStale()) {
          return {};
        }
        const verified = await verifyV3ModuleBeforeHandoff(targetPluginId, targetVersion, targetVersion);
        if (isStale()) {
          return {};
        }
        const capabilities = verified.requiredCapabilities ?? [];
        const authorized = verified.ok && capabilities.includes("serial");
        if (!authorized) {
          const reason = !verified.ok
            ? (verified.reason || "unavailable")
            : "serial_capability_not_declared";
          await conn.lease.close().catch(() => {});
          await revokeV3ModuleRuntime(targetPluginId);
          return {
            error: isZh
              ? `插件状态检查失败（${reason}），已停用插件并中止串口直连。`
              : `Plugin check failed (${reason}); disposed plugin and aborted direct connect.`,
          };
        }
        if (!conn.lease.isOpen) {
          return {
            error: isZh
              ? "串口在连接确认期间已断开，请重试。"
              : "Serial port disconnected before connection completed. Try again.",
          };
        }
        await workshopV3Runtime.attachSerialLease(targetPluginId, conn.lease);
        attached = true;
        return {
          message: isZh
            ? `已将串口直连至 ${targetPluginId} v${targetVersion}。`
            : `Connected serial port directly to ${targetPluginId} v${targetVersion}.`,
        };
      } finally {
        if (pendingDirectLeaseRef.current === conn.lease) {
          pendingDirectLeaseRef.current = null;
        }
        if (!attached) {
          await conn.lease.close().catch(() => {});
        }
      }
    }
    if (conn.status === "cancelled") {
      return {
        message: isZh ? "已取消串口选择。" : "Serial port selection cancelled.",
      };
    }
    if (conn.error === "serial_no_ports") {
      return {
        error: isZh
          ? "未检测到可用串口设备（serial_no_ports），请先接入测色硬件并检查 USB 线缆或系统驱动后重试。"
          : "No serial devices detected (serial_no_ports). Connect your colorimeter and check the USB cable or driver, then retry.",
      };
    }
    if (conn.error === "serial_all_ports_busy") {
      return {
        error: isZh
          ? "当前检测到的串口均已被占用（serial_all_ports_busy），请先释放占用中的串口后重试。"
          : "All detected serial ports are currently busy (serial_all_ports_busy). Release an occupied port and retry.",
      };
    }
    return {
      error: isZh
        ? `串口直连失败（${conn.error}），请确认插件已获串口授权并重新选择空闲串口。`
        : `Direct serial connection failed (${conn.error}). Verify plugin serial permission and pick an idle port.`,
    };
  }, [activeV3PluginId, activeV3InstanceKey, revokeV3ModuleRuntime]);
  const language = useSettingsStore((state) => state.language);
  const lang = language;
  const theme = useSettingsStore((state) => state.theme);
  const workspace = useWorkspaceMode();
  const view = useWorkshopStore((state) => state.view);
  const activeModule = useWorkshopStore(
    (state) => state.activeModule,
  );
  const catalogStatus = useWorkshopStore(
    (state) => state.catalogStatus,
  );
  const runtimeMode = useWorkshopStore(
    (state) => state.runtimeMode,
  );
  const pendingRecipeSource = useWorkshopStore(
    (state) => state.pendingRecipeSource,
  );
  const setView = useWorkshopStore((state) => state.setView);
  const openModule = useWorkshopStore((state) => state.openModule);
  const returnHome = useWorkshopStore((state) => state.returnHome);
  const setCatalogStatus = useWorkshopStore(
    (state) => state.setCatalogStatus,
  );
  const setRuntimeMode = useWorkshopStore(
    (state) => state.setRuntimeMode,
  );
  const setActiveRuntimeContext = useWorkshopStore(
    (state) => state.setActiveRuntimeContext,
  );
  const clearPendingRecipe = useWorkshopStore(
    (state) => state.clearPendingRecipe,
  );
  const setDiagnostics = useWorkshopStore(
    (state) => state.setDiagnostics,
  );

  const [modules, setModules] = useState<InstalledWorkshopModule[]>([]);
  const [catalog, setCatalog] = useState<WorkshopCatalog | null>(null);
  const [retainedProjects, setRetainedProjects] = useState<
    ReadonlySet<string>
  >(new Set());
  const [loadingModules, setLoadingModules] = useState(true);
  const [operationError, setOperationError] = useState<string | null>(
    null,
  );
  const [busyModuleId, setBusyModuleId] = useState<string | null>(
    null,
  );
  const nextInstallId = useRef(0);
  const [archiveInstalls, setArchiveInstalls] = useState<Array<WorkshopArchiveInstallProgress & { id: number }>>([]);
  const [detailsUrl, setDetailsUrl] = useState<string | null>(null);
  const [permissionPrompt, setPermissionPrompt] =
    useState<PermissionPrompt | null>(null);
  const [uninstallPrompt, setUninstallPrompt] =
    useState<UninstallPrompt | null>(null);
  const [githubRepository, setGithubRepository] = useState("");
  const [githubVersion, setGithubVersion] = useState("");
  const [returningHome, setReturningHome] = useState(false);
  const [backendSetup, setBackendSetup] = useState<BackendSetupState | null>(null);
  const [backendRefreshKey, setBackendRefreshKey] = useState(0);
  const [uninstallReport, setUninstallReport] =
    useState<WorkshopUninstallReport | null>(null);
  const [materialImportPrompt, setMaterialImportPrompt] =
    useState<MaterialImportPrompt | null>(null);
  const materialImportPromptRef = useRef<MaterialImportPrompt | null>(null);
  const backendSetupAttempt = useRef<BackendSetupAttempt | null>(null);
  const returnHomeTimerRef = useRef<number | null>(null);
  const snapshotIds = useRef(new Map<string, string>());

  /**
   * Gate opening a backend version on consent and successful preparation.
   * Frontend-only versions open immediately as before.
   * 后端版本需先授权并准备成功才打开；纯前端版本行为不变。
   */
  const ensureBackendReady = useCallback(
    async (
      module: InstalledWorkshopModule,
      version: string,
      proceed: () => void,
    ) => {
      const detail = moduleVersion(module, version);
      if (!detail?.backend) {
        proceed();
        return;
      }
      try {
        const status = await backendApi.status(module.module_id, version);
        if (!backendNeedsSetup(status)) {
          proceed();
          return;
        }
        setBackendSetup({
          module,
          version,
          status,
          phase: "review",
          progress: null,
          failureCode: null,
          taskId: status.preparation_task_id,
          proceed,
        });
      } catch {
        setOperationError(t("workshop.manager.operationError"));
      }
    },
    [backendApi, t],
  );

  const cancelPreparationTask = useCallback((moduleId: string, attempt: BackendSetupAttempt) => {
    if (attempt.taskId === null || attempt.cancelRequest !== null) return;
    attempt.cancelRequest = backendApi.cancel(moduleId, attempt.taskId).then(
      () => undefined,
      (error: unknown) => {
        attempt.cancelRequested = false;
        attempt.cancelRequest = null;
        if (backendSetupAttempt.current === attempt) {
          setBackendSetup((current) => current === null ? current : {
            ...current, cancelling: false, cancelErrorKey: backendActionErrorKey(error),
          });
        }
      },
    );
  }, [backendApi]);

  const confirmBackendSetup = useCallback(
    (acknowledgeUnreviewed: boolean, sources?: WorkshopDownloadPreferences) => {
      const setup = backendSetup;
      if (setup === null || setup.phase !== "review" || backendSetupAttempt.current !== null) return;
      const attempt: BackendSetupAttempt = { taskId: setup.taskId, cancelRequested: false, cancelRequest: null };
      backendSetupAttempt.current = attempt;
      setBackendSetup({ ...setup, phase: "preparing" });
      void authorizeAndPrepare(
        backendApi,
        setup.module.module_id,
        setup.version,
        acknowledgeUnreviewed,
        {
          sources,
          isCancelled: () => attempt.cancelRequested,
          onTask: (taskId) => {
            attempt.taskId = taskId;
            setBackendSetup((current) =>
              current === null ? current : { ...current, taskId },
            );
            if (attempt.cancelRequested) cancelPreparationTask(setup.module.module_id, attempt);
          },
          onProgress: (task) =>
            setBackendSetup((current) =>
              current === null ? current : { ...current, progress: task.progress },
            ),
        },
      )
        .then(async () => {
          await attempt.cancelRequest;
          setBackendSetup(null);
          setBackendRefreshKey((value) => value + 1);
          if (!attempt.cancelRequested) setup.proceed();
        })
        .catch(async (error: unknown) => {
          await attempt.cancelRequest;
          setBackendRefreshKey((value) => value + 1);
          if (attempt.cancelRequested) {
            setBackendSetup(null);
            return;
          }
          setBackendSetup((current) =>
            current === null
              ? current
              : {
                  ...current,
                  phase: "failed",
                  failureCode:
                    error instanceof BackendSetupError ? error.code : "request-failed",
                  failureDetail: error instanceof BackendSetupError ? error.detail : null,
                },
          );
        })
        .finally(() => {
          if (backendSetupAttempt.current === attempt) backendSetupAttempt.current = null;
        });
    },
    [backendApi, backendSetup, cancelPreparationTask],
  );

  const cancelBackendSetup = useCallback(() => {
    const setup = backendSetup;
    if (setup === null) {
      return;
    }
    const attempt = backendSetupAttempt.current;
    if (setup.phase === "preparing" && attempt !== null) {
      attempt.cancelRequested = true;
      setBackendSetup((current) => current === null ? current : {
        ...current, cancelling: true, cancelErrorKey: null,
      });
      cancelPreparationTask(setup.module.module_id, attempt);
      return;
    }
    setBackendSetup(null);
  }, [backendSetup, cancelPreparationTask]);

  const handleReturnHome = useCallback(() => {
    if (returnHomeTimerRef.current !== null) return;
    setReturningHome(true);
    returnHomeTimerRef.current = window.setTimeout(() => {
      returnHomeTimerRef.current = null;
      void retainWorkshopProject().then(returnHome).catch((error) => {
        setOperationError(error instanceof Error ? error.message : String(error));
      }).finally(() => setReturningHome(false));
    }, WORKSHOP_RUNTIME_CLOSE_GRACE_MS);
  }, [returnHome]);

  useEffect(
    () => () => {
      if (returnHomeTimerRef.current !== null) {
        window.clearTimeout(returnHomeTimerRef.current);
      }
    },
    [],
  );

  const applyMutation = useCallback(
    (module: InstalledWorkshopModule | null) => {
      if (module === null) {
        return;
      }
      setModules((current) => upsertModule(current, module));
    },
    [],
  );

  const loadModules = useCallback(async () => {
    setLoadingModules(true);
    try {
      const result = await api.listModules();
      if (!Array.isArray(result.modules)) {
        throw new Error("Invalid Workshop module-list response");
      }
      setModules(result.modules);
      setOperationError(null);
    } catch {
      setOperationError(t("workshop.manager.loadError"));
    } finally {
      setLoadingModules(false);
    }
  }, [api, t]);

  const loadCatalog = useCallback(async () => {
    setCatalogStatus("loading");
    try {
      const result = await api.fetchCatalog();
      setCatalog(result);
      setCatalogStatus(result.verified ? "ready" : "error");
    } catch {
      setCatalog(null);
      setCatalogStatus("error");
    }
  }, [api, setCatalogStatus]);

  useEffect(() => {
    void loadModules();
    void loadCatalog();
  }, [loadCatalog, loadModules]);

  useEffect(() => {
    if (runtimeModeOverride !== undefined) {
      setRuntimeMode(runtimeModeOverride);
      return;
    }
    const electronApi = (
      window as unknown as {
        electronAPI?: {
          getWorkshopRuntimeMode?: () => Promise<DesktopRuntimeInfo>;
        };
      }
    ).electronAPI;
    if (electronApi?.getWorkshopRuntimeMode === undefined) {
      setRuntimeMode("browser-restricted");
      return;
    }
    let cancelled = false;
    void electronApi
      .getWorkshopRuntimeMode()
      .then((result) => {
        if (!cancelled) {
          setRuntimeMode(
            result.mode === "desktop-secure" && !result.safeMode
              ? "desktop-secure"
              : "browser-restricted",
          );
        }
      })
      .catch(() => {
        if (!cancelled) {
          setRuntimeMode("browser-restricted");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [runtimeModeOverride, setRuntimeMode]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all(
      modules.map(async (module) => {
        try {
          const project = await projectStorage.latest(
            module.module_id,
          );
          return project === null ? null : module.module_id;
        } catch {
          return null;
        }
      }),
    ).then((ids) => {
      if (!cancelled) {
        setRetainedProjects(
          new Set(ids.filter((id): id is string => id !== null)),
        );
      }
    });
    return () => {
      cancelled = true;
    };
  }, [modules, projectStorage]);

  useEffect(() => {
    if (
      activeModule === null ||
      pendingRecipeSource === null ||
      activeModule.moduleId !== pendingRecipeSource.moduleId
    ) {
      return;
    }
    let cancelled = false;
    const timestamp = new Date().toISOString();
    void projectStorage
      .save({
        moduleId: activeModule.moduleId,
        projectId: `lumina-recipe-import-${Date.now()}`,
        schemaVersion: "lumina-recipe-import/v1",
        createdAt: timestamp,
        updatedAt: timestamp,
        project: {
          kind: "lumina-recipe-import",
          source: pendingRecipeSource,
        },
      })
      .then(() => {
        if (!cancelled) {
          clearPendingRecipe();
        }
      })
      .catch(() => {
        if (!cancelled) {
          setOperationError(
            t("workshop.manager.recipeImportSaveError"),
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [
    activeModule,
    clearPendingRecipe,
    pendingRecipeSource,
    projectStorage,
    t,
  ]);

  const catalogById = useMemo(
    () =>
      new Map(
        catalog?.verified
          ? catalog.modules.map((module) => [
              module.module_id,
              module,
            ])
          : [],
      ),
    [catalog],
  );

  const selectedModule = activeModule
    ? modules.find(
        (module) => module.module_id === activeModule.moduleId,
      ) ?? null
    : null;
  const selectedVersion =
    selectedModule && activeModule
      ? moduleVersion(selectedModule, activeModule.version)
      : null;

  useEffect(() => {
    if (
      activeModule === null ||
      selectedModule === null ||
      selectedVersion === null
    ) {
      setActiveRuntimeContext(null);
      return;
    }
    setActiveRuntimeContext({
      installSource: selectedModule.source,
      auditStatus: moduleAuditStatus(
        selectedModule,
        catalog,
        selectedVersion.version,
      ),
    });
  }, [
    activeModule,
    catalog,
    selectedModule,
    selectedVersion,
    setActiveRuntimeContext,
  ]);

  // Host dialog for `material.import`; Cancel, frame close, and request
  // timeout all resolve false. 取消、关闭模块或请求超时都视为未确认。
  const confirmMaterialImport = useCallback(
    (request: WorkshopMaterialImportConfirmation, signal: AbortSignal) =>
      new Promise<boolean>((resolve) => {
        if (signal.aborted) {
          resolve(false);
          return;
        }
        materialImportPromptRef.current?.finish(false);
        const prompt: MaterialImportPrompt = {
          request,
          finish: (confirmed) => {
            signal.removeEventListener("abort", onAbort);
            if (materialImportPromptRef.current === prompt) {
              materialImportPromptRef.current = null;
              setMaterialImportPrompt(null);
            }
            resolve(confirmed);
          },
        };
        const onAbort = () => prompt.finish(false);
        signal.addEventListener("abort", onAbort, { once: true });
        materialImportPromptRef.current = prompt;
        setMaterialImportPrompt(prompt);
      }),
    [],
  );
  useEffect(
    () => () => materialImportPromptRef.current?.finish(false),
    [],
  );
  const materialImportModule = materialImportPrompt
    ? modules.find(
        (module) =>
          module.module_id === materialImportPrompt.request.identity.moduleId,
      ) ?? null
    : null;
  const materialImportVersion = materialImportModule && materialImportPrompt
    ? moduleVersion(
        materialImportModule,
        materialImportPrompt.request.identity.moduleVersion,
      )
    : null;

  const handlers = useMemo(
    () =>
      createWorkshopManagerHandlers({
        storage: projectStorage,
        locale: () =>
          useSettingsStore.getState().language === "zh"
            ? "zh-CN"
            : "en-US",
        theme: () => useSettingsStore.getState().theme,
        onDiagnostics: setDiagnostics,
        backend: backendApi,
        materialImport: { confirm: confirmMaterialImport },
      }),
    [backendApi, confirmMaterialImport, projectStorage, setDiagnostics],
  );
  const syntheticHandlers = useMemo(
    () => createSyntheticWorkshopHandlers(),
    [],
  );
  const uiState = useMemo(
    () =>
      createWorkshopUiState(
        language === "zh" ? "zh-CN" : "en-US",
        theme,
      ),
    [language, theme],
  );

  const runModuleMutation = useCallback(
    async (
      moduleId: string,
      operation: () => Promise<{
        module: InstalledWorkshopModule | null;
      }>,
    ) => {
      setBusyModuleId(moduleId);
      setOperationError(null);
      try {
        const result = await operation();
        if (result.module === null) {
          setModules((current) =>
            current.filter(
              (module) => module.module_id !== moduleId,
            ),
          );
        } else {
          applyMutation(result.module);
        }
        return result.module;
      } catch (error: unknown) {
        const { code, status } = workshopRequestFailure(error);
        if (code === "registry-download-network-error" || code === "registry-download-failed") {
          setOperationError(t(status === 504
            ? "workshop.manager.downloadTimeout"
            : "workshop.manager.downloadNetworkError"));
        } else {
          setOperationError(t(code === "registry-catalog-unavailable"
            ? "workshop.manager.catalogUnavailable"
            : "workshop.manager.operationError"));
        }
        return null;
      } finally {
        setBusyModuleId(null);
      }
    },
    [applyMutation, t],
  );

  const activateAndMountV3Module = useCallback(
    async (
      module: InstalledWorkshopModule,
      version: string,
      isCandidate: boolean,
    ) => {
      if (isCandidate) {
        const activated = await api.activateModule(module.module_id, version);
        if (activated.module) {
          applyMutation(activated.module);
        }
      }
      const catalogResp = await fetch("/api/workshop/v1/v3/catalog").catch(() => null);
      let entry = "index.js";
      let nativeApi = { min: "1.0.0", maxExclusive: "2.0.0" };
      let requiredCapabilities: string[] = [];
      if (catalogResp?.ok) {
        const catalogData = (await catalogResp.json()) as {
          installed?: Record<string, { entry?: string | null; required_capabilities?: string[] }>;
        };
        const inst = catalogData.installed?.[module.module_id];
        if (inst?.entry) entry = inst.entry;
        if (Array.isArray(inst?.required_capabilities)) {
          requiredCapabilities = inst.required_capabilities;
        }
      }
      const detail = moduleVersion(module, version);
      if (detail) {
        nativeApi = {
          min: detail.workshop_api_min,
          maxExclusive: detail.workshop_api_max_exclusive,
        };
      }
      await ensureWorkshopV3Bootstrapped();
      const alreadyActive = workshopV3Runtime.getActiveInstance(module.module_id);
      const instanceKey = await workshopV3Runtime.activate({
        manifestVersion: 3,
        id: module.module_id,
        version,
        entry,
        nativeApi,
        requiredCapabilities,
        source: module.source,
      }, alreadyActive?.manifest.version === version ? { reuseActive: true } : undefined);
      activeV3InstanceKeyRef.current = instanceKey;
      setActiveV3PluginId(module.module_id);
      setActiveV3InstanceKey(instanceKey);
      const workspaceTab = workshopV3Registry.listBySlot("workspace.tab").find((item) => item.moduleId === module.module_id);
      if (workspaceTab) {
        useWidgetStore.getState().setActiveTab(`workshop-plugin:${workspaceTab.qualifiedId}`);
        return;
      }
      const materialTab = workshopV3Registry.listBySlot("materials.tab").find((item) => item.moduleId === module.module_id);
      if (materialTab) {
        useWidgetStore.getState().setActiveTab(`material-plugin:${materialTab.qualifiedId}`);
      }
    },
    [api, applyMutation],
  );

  const requestStagedCandidate = useCallback(
    (module: InstalledWorkshopModule, alreadyApproved: ReadonlyArray<WorkshopPermission["name"]> = []) => {
      const candidateVersion = module.candidate_version;
      if (candidateVersion === null) {
        return;
      }
      const candidate = moduleVersion(module, candidateVersion);
      if (candidate === null) {
        setOperationError(t("workshop.manager.operationError"));
        return;
      }
      if (candidate.manifest_version === 3) {
        void activateAndMountV3Module(module, candidateVersion, true).catch(() => {
          setOperationError(t("workshop.manager.operationError"));
        });
        return;
      }
      if (!canOpenModule(module, runtimeMode)) {
        return;
      }
      const currentPermissions = new Set(
        moduleVersion(
          module,
          module.active_version,
        )?.permissions.map((permission) => permission.name) ?? [],
      );
      const added = candidate.permissions.filter(
        (permission) => !currentPermissions.has(permission.name) && !alreadyApproved.includes(permission.name),
      );
      const confirm = () =>
        void ensureBackendReady(module, candidateVersion, () =>
          openModule(module.module_id, candidateVersion),
        );
      if (added.length > 0) {
        setPermissionPrompt({
          kind: "staged",
          added,
          confirm,
        });
        return;
      }
      confirm();
    },
    [activateAndMountV3Module, catalogById, ensureBackendReady, openModule, runtimeMode, t],
  );

  const runArchiveInstall = useCallback(async (
    moduleId: string,
    install: (listener: ArchiveProgressListener) => Promise<WorkshopMutation>,
  ) => {
    const id = ++nextInstallId.current;
    setArchiveInstalls((current) => [...current, { id, phase: "resolving" }]);
    try {
      return await runModuleMutation(moduleId, () => install((progress) => {
        setArchiveInstalls((current) => current.map((item) => item.id === id ? { ...progress, id } : item));
      }));
    } finally {
      setArchiveInstalls((current) => current.filter((item) => item.id !== id));
    }
  }, [runModuleMutation]);

  const installUpdate = useCallback(async (
    module: InstalledWorkshopModule,
    version: WorkshopCatalogVersion,
    alreadyApproved?: ReadonlyArray<WorkshopPermission["name"]>,
  ) => {
    const installed = await runArchiveInstall(
      module.module_id,
      (listener) =>
        api.installRegistry(
          module.module_id,
          version.version,
          listener,
          version.manifest_version === 3 ? detectClientPlatform() : undefined,
        ),
    );
    if (installed !== null) {
      requestStagedCandidate(installed, alreadyApproved);
    }
  }, [api, requestStagedCandidate, runArchiveInstall]);

  const requestUpdate = useCallback(
    (
      module: InstalledWorkshopModule,
      version: WorkshopCatalogVersion,
    ) => {
      // The v1 catalog carries default text. New packages can supply
      // translated reasons in their verified, staged manifest.
      if (version.workshop_api_min && (compareWorkshopSemver(version.workshop_api_min, "1.2.0") ?? -1) >= 0) {
        void installUpdate(module, version);
        return;
      }
      const currentPermissions = new Set(
        moduleVersion(module, module.active_version)?.permissions.map(
          (permission) => permission.name,
        ) ?? [],
      );
      const added = version.permissions.filter(
        (permission) => !currentPermissions.has(permission.name),
      );
      if (added.length > 0) {
        setPermissionPrompt({
          kind: "update",
          added,
          confirm: () => {
            void installUpdate(module, version, added.map((permission) => permission.name));
          },
        });
        return;
      }
      void installUpdate(module, version);
    },
    [installUpdate],
  );

  const openView = useCallback(
    (
      next: "installed" | "discover" | "developer" | "storage",
    ) => {
      setView(next);
      if (next === "discover") {
        void loadCatalog();
      }
    },
    [loadCatalog, setView],
  );

  const prepareCandidate = useCallback(
    async (moduleId: string, moduleVersionValue: string) => {
      const module = modules.find(
        (item) => item.module_id === moduleId,
      );
      const snapshotId = await projectStorage.snapshotModule(
        moduleId,
        module?.active_version ?? moduleVersionValue,
      );
      snapshotIds.current.set(moduleId, snapshotId);
    },
    [modules, projectStorage],
  );

  const activateCandidate = useCallback(
    async (moduleId: string, version: string) => {
      const result = await api.activateModule(moduleId, version);
      if (result.module) {
        applyMutation(result.module);
      }
      const snapshotId = snapshotIds.current.get(moduleId);
      if (snapshotId) {
        await projectStorage.deleteSnapshot(moduleId, snapshotId);
        snapshotIds.current.delete(moduleId);
      }
    },
    [api, applyMutation, projectStorage],
  );

  const handleRuntimeFailure = useCallback(
    async (failure: { moduleId: string }) => {
      const snapshotId = snapshotIds.current.get(failure.moduleId);
      if (snapshotId) {
        await projectStorage.restoreSnapshot(
          failure.moduleId,
          snapshotId,
        );
        await projectStorage.deleteSnapshot(
          failure.moduleId,
          snapshotId,
        );
        snapshotIds.current.delete(failure.moduleId);
      }
      const result = await api.recordRuntimeFailure(
        failure.moduleId,
      );
      if (result.module) {
        applyMutation(result.module);
      }
    },
    [api, applyMutation, projectStorage],
  );

  const handleRuntimeSuccess = useCallback(
    async (moduleId: string) => {
      const result = await api.recordRuntimeSuccess(moduleId);
      if (result.module) {
        applyMutation(result.module);
      }
    },
    [api, applyMutation],
  );

  const confirmUninstall = useCallback(async () => {
    if (uninstallPrompt === null) {
      return;
    }
    const { module, deleteProjects, deleteTaskData, retainModels } =
      uninstallPrompt;
    setUninstallPrompt(null);
    await revokeV3ModuleRuntime(module.module_id);
    const result = await runModuleMutation(module.module_id, async () => {
      if (!moduleHasBackend(module)) {
        return api.uninstallModule(module.module_id, deleteProjects);
      }
      const response = await api.uninstallModule(
        module.module_id,
        deleteProjects,
        { deleteTaskData, retainModels },
      );
      if (response.uninstall_report) {
        setUninstallReport(response.uninstall_report);
      }
      return response;
    });
    if (deleteProjects) {
      await projectStorage.deleteModuleProjects(module.module_id);
      setRetainedProjects((current) => {
        const next = new Set(current);
        next.delete(module.module_id);
        return next;
      });
    }
    if (result?.official_uninstalled) {
      applyMutation(result);
    }
  }, [
    api,
    applyMutation,
    projectStorage,
    revokeV3ModuleRuntime,
    runModuleMutation,
    uninstallPrompt,
  ]);

  const installLocal = useCallback(
    async (file: File | undefined) => {
      if (
        file === undefined ||
        !file.name.toLowerCase().endsWith(".lumina-workshop")
      ) {
        setOperationError(t("workshop.manager.localInvalid"));
        return;
      }
      const result = await runArchiveInstall("local-install", (listener) =>
        api.installLocal(file, listener),
      );
      if (result !== null) {
        requestStagedCandidate(result);
      }
    },
    [api, requestStagedCandidate, runArchiveInstall, t],
  );

  const installGithub = useCallback(async () => {
    if (
      !/^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(
        githubRepository,
      ) ||
      !/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/.test(
        githubVersion,
      )
    ) {
      setOperationError(t("workshop.manager.githubInvalid"));
      return;
    }
    const result = await runArchiveInstall("github-install", (listener) =>
      api.installGithub(githubRepository, githubVersion, listener),
    );
    if (result !== null) {
      requestStagedCandidate(result);
    }
  }, [
    api,
    githubRepository,
    githubVersion,
    requestStagedCandidate,
    runArchiveInstall,
    t,
  ]);

  const installRegistry = useCallback(
    async (
      moduleId: string,
      version: string,
      platform?: "darwin" | "win32" | "linux" | "web",
    ) => {
      const result = await runArchiveInstall(moduleId, (listener) =>
        api.installRegistry(moduleId, version, listener, platform),
      );
      if (result !== null) {
        requestStagedCandidate(result);
      }
    },
    [api, requestStagedCandidate, runArchiveInstall],
  );

  const restoreOfficialSeed = useCallback(
    async (moduleId: string) => {
      const result = await runModuleMutation(moduleId, () =>
        api.restoreOfficialSeed(moduleId),
      );
      if (result !== null) {
        requestStagedCandidate(result);
      }
    },
    [api, requestStagedCandidate, runModuleMutation],
  );

  // Rendered outside the module frame in both the runtime and manager views.
  const materialImportDialog = materialImportPrompt ? (
    <MaterialImportDialog
      request={materialImportPrompt.request}
      moduleName={
        materialImportModule
          ? moduleDisplayName(
              materialImportModule,
              materialImportPrompt.request.identity.moduleVersion,
              lang,
            )
          : materialImportPrompt.request.identity.moduleId
      }
      publisher={materialImportVersion?.publisher ?? null}
      reviewLevel={
        materialImportModule
          ? t(`workshop.manager.source.${sourceKey(materialImportModule)}`)
          : t("workshop.manager.source.unreviewed")
      }
      onConfirm={() => materialImportPrompt.finish(true)}
      onCancel={() => materialImportPrompt.finish(false)}
    />
  ) : null;

  if (selectedModule && selectedVersion && activeModule) {
    return (
      <div
        data-testid="workshop-runtime-shell"
        className="flex h-full min-h-0 w-full overflow-hidden"
      >
        <nav
          aria-label={t("workshop.title")}
          className="relative z-20 flex w-9 shrink-0 items-start justify-center border-r border-[color:var(--surface-outline)] bg-[color:var(--surface-section-muted)] pt-1"
        >
          <button
            type="button"
            onClick={handleReturnHome}
            disabled={returningHome}
            className="inline-grid size-8 shrink-0 place-items-center rounded-lg text-slate-600 transition-colors hover:bg-[color:var(--surface-panel)] focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] dark:text-slate-300"
            aria-label={t("workshop.back")}
            title={t("workshop.back")}
          >
            <span aria-hidden="true">←</span>
          </button>
        </nav>
        <div
          data-testid="workshop-module-viewport"
          className="h-full min-h-0 min-w-0 flex-1 overflow-hidden"
        >
          <FrameComponent
            module={{
              moduleId: activeModule.moduleId,
              moduleVersion: activeModule.version,
              displayName: localized(selectedVersion.name, lang),
              source: selectedModule.source,
              official: selectedModule.official,
              enabled: selectedModule.enabled,
              runtimeUrl: selectedVersion.runtime_url,
              workshopApi: {
                min: selectedVersion.workshop_api_min,
                maxExclusive:
                  selectedVersion.workshop_api_max_exclusive,
              },
              permissions: selectedVersion.permissions.map(
                (permission) => permission.name,
              ),
              candidate:
                selectedModule.candidate_version ===
                activeModule.version,
              previousVersion: selectedModule.previous_version,
              consecutiveStartFailures:
                selectedModule.consecutive_start_failures,
              hasBackend: Boolean(selectedVersion.backend),
              projectSnapshotProtocol: selectedVersion.project_snapshot_protocol,
              projectSnapshotSchemas: selectedVersion.project_snapshot_schemas,
            }}
            onBackendPresence={(moduleId) => backendApi.presence(moduleId)}
            runtimeMode={frameRuntimeMode(runtimeMode)}
            handlers={handlers}
            uiState={uiState}
            syntheticHandlers={syntheticHandlers}
            prepareCandidate={prepareCandidate}
            activateCandidate={activateCandidate}
            onStartSuccess={handleRuntimeSuccess}
            onStartFailure={handleRuntimeFailure}
            disableVersion={(moduleId) =>
              api
                .setModuleEnabled(moduleId, false)
                .then((result) => {
                  if (result.module) {
                    applyMutation(result.module);
                  }
                })
            }
          />
        </div>
        {materialImportDialog}
      </div>
    );
  }

  return (
    <div
      className={cx(
        resolvePanelSurfaceClass(workspace.mode),
        "flex flex-col gap-5",
      )}
    >
      <div className="mx-auto flex w-full max-w-[96rem] flex-col gap-5">
        <PanelIntro
          eyebrow={t("workshop.manager.eyebrow")}
          title={t("workshop.title")}
          description={t("workshop.manager.description")}
          action={
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setHardwarePanelOpen((open) => !open)}
              label={t(
                hardwarePanelOpen
                  ? "workshop.manager.hardwareHide"
                  : "workshop.manager.hardwareConnect",
              )}
            />
          }
        />

        {hardwarePanelOpen || (activeV3PluginId && activeV3InstanceKey && !workspaceTabs.some((tab) => tab.moduleId === activeV3PluginId) && !materialTabs.some((tab) => tab.moduleId === activeV3PluginId)) ? (
          <V3PluginErrorBoundary pluginId="workshop-v3-hardware">
            {hardwarePanelOpen ? (
              <HardwareConnectBar
                language={language === "zh" ? "zh" : "en"}
                onSelectDirect={handleSelectHardwareCandidate}
                onDirectConnect={activeV3PluginId ? handleDirectConnectHardware : undefined}
                onSelectCandidate={handleSelectHardwareCandidate}
              />
            ) : null}
            {activeV3PluginId && activeV3InstanceKey && !workspaceTabs.some((tab) => tab.moduleId === activeV3PluginId) && !materialTabs.some((tab) => tab.moduleId === activeV3PluginId) ? (
              <div className="mt-3 rounded-[10px] border border-[var(--surface-card-outline)] bg-[var(--surface-card)] p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[var(--text-primary)]">
                    {language === "zh"
                      ? `已激活插件：${activeV3PluginId}`
                      : `Active plugin: ${activeV3PluginId}`}
                  </span>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={handleDisposeV3Click}
                    label={language === "zh" ? "停用并释放插件" : "Dispose Plugin"}
                  />
                </div>
                <V3PluginErrorBoundary key={activeV3InstanceKey} pluginId={activeV3PluginId}>
                  <V3PluginMountHost
                    pluginId={activeV3PluginId}
                    instanceKey={activeV3InstanceKey}
                  />
                </V3PluginErrorBoundary>
              </div>
            ) : null}
          </V3PluginErrorBoundary>
        ) : null}

        <nav
          aria-label={t("workshop.manager.navigation")}
          className="inline-flex w-fit rounded-2xl border border-[color:var(--surface-outline)] bg-[color:var(--surface-section-muted)] p-1"
        >
          {(["installed", "discover", "developer", "storage"] as const).map(
            (item) => (
              <button
                key={item}
                type="button"
                aria-current={view === item ? "page" : undefined}
                onClick={() => openView(item)}
                className={cx(
                  "min-h-9 rounded-xl px-4 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)]",
                  view === item
                    ? "bg-white text-slate-900 shadow-[var(--shadow-control)] dark:bg-slate-800 dark:text-slate-50"
                    : "text-slate-600 hover:text-slate-900 dark:text-slate-300 dark:hover:text-slate-50",
                )}
              >
                {t(`workshop.manager.view.${item}`)}
              </button>
            ),
          )}
        </nav>

        {operationError ? (
          <StatusBanner tone="error">{operationError}</StatusBanner>
        ) : null}

        {archiveInstalls.map((item) => (
          <div className="px-3 py-2" key={item.id}>
            <p role="status" className="text-sm font-medium text-slate-700 dark:text-slate-200">
              {t(`workshop.manager.archive.${item.phase}`)}
            </p>
            {item.download ? (
              <DownloadProgressDetails download={item.download} uploading={item.phase === "uploading"} />
            ) : null}
          </div>
        ))}

        {!loadingModules &&
        activeModule !== null &&
        (selectedModule === null || selectedVersion === null) ? (
          <StatusBanner tone="warning">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span>
                {t("workshop.manager.recipeModuleMissing")
                  .replace("{id}", activeModule.moduleId)
                  .replace("{version}", activeModule.version)}
              </span>
              <Button
                label={t(
                  "workshop.manager.recipeModuleDiscover",
                )}
                variant="secondary"
                onClick={() => openView("discover")}
              />
            </div>
          </StatusBanner>
        ) : null}

        {view === "installed" ? (
          loadingModules ? (
            <p role="status" className="text-sm text-slate-500 dark:text-slate-400">
              {t("workshop.manager.loading")}
            </p>
          ) : modules.length === 0 ? (
            <StatusBanner tone="info">
              {t("workshop.manager.noInstalled")}
            </StatusBanner>
          ) : (
            <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
              {modules.map((module) => (
                <InstalledCard
                  key={module.module_id}
                  module={module}
                  catalogModule={catalogById.get(module.module_id)}
                  retained={retainedProjects.has(module.module_id)}
                  runtimeMode={runtimeMode}
                  busy={busyModuleId === module.module_id}
                  onOpen={(version) => {
                    const targetDetail = moduleVersion(module, version);
                    if (targetDetail?.manifest_version === 3) {
                      void activateAndMountV3Module(module, version, false).catch(() => {
                        setOperationError(t("workshop.manager.operationError"));
                      });
                      return;
                    }
                    void ensureBackendReady(module, version, () =>
                      openModule(module.module_id, version),
                    );
                  }}
                  onOpenCandidate={() =>
                    requestStagedCandidate(module)
                  }
                  onDetails={setDetailsUrl}
                  onUpdate={(version) =>
                    requestUpdate(module, version)
                  }
                  onRollback={() =>
                    void runModuleMutation(module.module_id, async () => {
                      await revokeV3ModuleRuntime(module.module_id);
                      return api.rollbackModule(module.module_id);
                    })
                  }
                  onToggle={() =>
                    void runModuleMutation(module.module_id, async () => {
                      if (module.enabled) {
                        await revokeV3ModuleRuntime(module.module_id);
                      }
                      return api.setModuleEnabled(
                        module.module_id,
                        !module.enabled,
                      );
                    })
                  }
                  onUninstall={() =>
                    setUninstallPrompt({
                      module,
                      deleteProjects: false,
                      deleteTaskData: false,
                      retainModels: false,
                    })
                  }
                  onRestore={() =>
                    void restoreOfficialSeed(module.module_id)
                  }
                  backendApi={backendApi}
                  backendRefreshKey={backendRefreshKey}
                  onPrepareBackend={(version, status) => {
                    setBackendSetup({
                      module,
                      version,
                      status,
                      phase: "review",
                      progress: null,
                      failureCode: null,
                      taskId: status.preparation_task_id,
                      proceed: () => undefined,
                    });
                  }}
                />
              ))}
            </div>
          )
        ) : null}

        {view === "discover" ? (
          catalogStatus === "loading" ? (
            <p role="status" className="text-sm text-slate-500 dark:text-slate-400">
              {t("workshop.manager.catalogLoading")}
            </p>
          ) : catalogStatus === "error" || !catalog?.verified ? (
            <StatusBanner
              tone="error"
              action={
                <Button
                  label={t("workshop.manager.retry")}
                  variant="secondary"
                  size="sm"
                  onClick={() => void loadCatalog()}
                />
              }
            >
              {t(catalog ? "workshop.manager.catalogInvalid" : "workshop.manager.catalogUnavailable")}
            </StatusBanner>
          ) : (
            <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
              {catalog.modules.map((module) => {
                const installedModule = modules.find(
                  (installedItem) =>
                    installedItem.module_id === module.module_id,
                );
                const candidate = newestInstallableVersion(
                  module,
                  installedModule?.active_version ?? null,
                );
                const installedIconUrl =
                  installedModule?.version_details.at(-1)?.icon_url ??
                  installedModule?.icon_url ??
                  null;
                return (
                  <article
                    key={module.module_id}
                    className={cx(
                      resolveSectionCardClass("standard"),
                      "flex min-h-64 flex-col gap-4",
                    )}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <ModuleIcon
                        source={
                          module.official ? "official" : "community"
                        }
                        iconUrl={installedIconUrl ?? module.icon_url ?? null}
                      />
                      <span className="rounded-full border border-[color:var(--surface-outline)] px-2.5 py-1 text-[11px] font-semibold text-slate-600 dark:text-slate-300">
                        {t(
                          `workshop.manager.source.${
                            module.official
                              ? "official"
                              : "community"
                          }`,
                        )}
                      </span>
                    </div>
                    <div className="flex-1">
                      <h3 className="text-xl font-semibold tracking-tight text-slate-900 dark:text-slate-50">
                        {localized(module.name, lang)}
                      </h3>
                      <p className="mt-2 text-sm leading-6 text-slate-600 dark:text-slate-300">
                        {localized(module.description, lang)}
                      </p>
                      <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">
                        {module.publisher}
                      </p>
                    </div>
                    {candidate ? (
                      <Button
                        label={t("workshop.manager.install")}
                        onClick={() => {
                          const installedModule = modules.find(
                            (item) =>
                              item.module_id === module.module_id,
                          );
                          if (installedModule) {
                            requestUpdate(
                              installedModule,
                              candidate,
                            );
                          } else {
                            void installRegistry(
                              module.module_id,
                              candidate.version,
                              candidate.manifest_version === 3
                                ? detectClientPlatform()
                                : undefined,
                            );
                          }
                        }}
                      />
                    ) : (
                      <p className="text-xs text-slate-500 dark:text-slate-400">
                        {t("workshop.manager.installedCurrent")}
                      </p>
                    )}
                  </article>
                );
              })}
            </div>
          )
        ) : null}

        {view === "storage" ? <StorageOverview api={backendApi} /> : null}

        {view === "developer" ? (
          <div className="grid gap-5 lg:grid-cols-2">
            <section className={resolveSectionCardClass("standard")}>
              <h3 className="text-lg font-semibold text-slate-900 dark:text-slate-50">
                {t("workshop.manager.localTitle")}
              </h3>
              <p className="mt-2 text-sm leading-6 text-slate-600 dark:text-slate-300">
                {t("workshop.manager.localDescription")}
              </p>
              <label className="mt-5 block text-sm font-medium text-slate-700 dark:text-slate-200">
                <span>{t("workshop.manager.localPackage")}</span>
                <input
                  type="file"
                  onClick={nativeFileInput("workshop")}
                  accept=".lumina-workshop"
                  className="mt-2 block w-full text-sm text-slate-600 file:mr-3 file:rounded-xl file:border-0 file:bg-blue-600 file:px-3 file:py-2 file:text-white dark:text-slate-300"
                  onChange={(event) =>
                    void installLocal(event.target.files?.[0])
                  }
                />
              </label>
            </section>

            <section className={resolveSectionCardClass("standard")}>
              <h3 className="text-lg font-semibold text-slate-900 dark:text-slate-50">
                {t("workshop.manager.githubTitle")}
              </h3>
              <div className="mt-5 flex flex-col gap-4">
                <label className="text-sm font-medium text-slate-700 dark:text-slate-200">
                  <span>{t("workshop.manager.githubRepository")}</span>
                  <input
                    type="url"
                    value={githubRepository}
                    onChange={(event) =>
                      setGithubRepository(event.target.value)
                    }
                    className={cx(workstationInputClass, "mt-2")}
                    placeholder={t(
                      "workshop.manager.githubPlaceholder",
                    )}
                  />
                </label>
                <label className="text-sm font-medium text-slate-700 dark:text-slate-200">
                  <span>{t("workshop.manager.exactVersion")}</span>
                  <input
                    type="text"
                    value={githubVersion}
                    onChange={(event) =>
                      setGithubVersion(event.target.value)
                    }
                    className={cx(workstationInputClass, "mt-2")}
                    placeholder="1.0.0"
                  />
                </label>
                <Button
                  label={t("workshop.manager.installGithub")}
                  onClick={() => void installGithub()}
                  loading={busyModuleId === "github-install"}
                  variant="primary"
                />
              </div>
            </section>
          </div>
        ) : null}
      </div>

      {detailsUrl ? (
        <ModuleDetails
          detailsUrl={detailsUrl}
          api={api}
          onClose={() => setDetailsUrl(null)}
        />
      ) : null}

      {backendSetup ? (
        <BackendSetupDialog
          moduleName={moduleDisplayName(
            backendSetup.module,
            backendSetup.version,
            lang,
          )}
          status={backendSetup.status}
          phase={backendSetup.phase}
          progress={backendSetup.progress}
          cancelling={backendSetup.cancelling}
          failureCode={backendSetup.failureCode}
          failureDetail={backendSetup.failureDetail}
          cancelError={
            backendSetup.cancelErrorKey
              ? t("workshop.backend.cancelFailed").replace("{reason}", t(backendSetup.cancelErrorKey))
              : null
          }
          onConfirm={confirmBackendSetup}
          onRetry={() =>
            setBackendSetup((current) =>
              current === null
                ? current
                : { ...current, phase: "review", taskId: null, failureCode: null, failureDetail: null },
            )
          }
          onCancel={cancelBackendSetup}
        />
      ) : null}

      {materialImportDialog}

      {uninstallReport ? (
        <UninstallReportDialog
          report={uninstallReport}
          onClose={() => setUninstallReport(null)}
        />
      ) : null}

      {permissionPrompt ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t(
            permissionPrompt.kind === "staged"
              ? "workshop.manager.permissionInstallTitle"
              : "workshop.manager.permissionTitle",
          )}
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4 backdrop-blur-sm"
        >
          <section className="panel-section w-full max-w-lg rounded-[28px] p-5 shadow-2xl" style={{ background: "var(--surface-panel-strong)" }}>
            <div className="flex items-start justify-between gap-3">
              <h2 className="text-xl font-semibold tracking-tight text-slate-900 dark:text-slate-50">
                {t(
                  permissionPrompt.kind === "staged"
                    ? "workshop.manager.permissionInstallTitle"
                    : "workshop.manager.permissionTitle",
                )}
              </h2>
              <CloseButton label={t("common_close")} onClick={() => setPermissionPrompt(null)} />
            </div>
            <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">
              {t(
                permissionPrompt.kind === "staged"
                  ? "workshop.manager.permissionInstallDescription"
                  : "workshop.manager.permissionDescription",
              )}
            </p>
            <h3 className="mt-5 text-sm font-semibold text-slate-900 dark:text-slate-50">
              {t(
                permissionPrompt.kind === "staged"
                  ? "workshop.manager.requestedPermissions"
                  : "workshop.manager.newPermissions",
              )}
            </h3>
            <ul className="mt-2 flex flex-col gap-2">
              {permissionPrompt.added.map((permission) => (
                <li
                  key={permission.name}
                  className="rounded-2xl border border-[color:var(--surface-outline)] p-3"
                >
                  <p className="text-sm font-semibold text-slate-900 dark:text-slate-50">
                    {t(permissionTranslationKey(permission.name))}
                  </p>
                  <p className="mt-1 text-xs leading-5 text-slate-600 dark:text-slate-300">
                    {(lang === "zh" ? permission.reason_i18n?.zh_cn : permission.reason_i18n?.en_us)
                      ?? permission.reason}
                  </p>
                </li>
              ))}
            </ul>
            <div className="mt-5 flex justify-end gap-2">
              <Button
                label={t("workshop.manager.cancel")}
                variant="secondary"
                onClick={() => setPermissionPrompt(null)}
              />
              <Button
                label={t(
                  permissionPrompt.kind === "staged"
                    ? "workshop.manager.confirmPermissionsAndOpen"
                    : "workshop.manager.confirmPermissions",
                )}
                onClick={() => {
                  const prompt = permissionPrompt;
                  setPermissionPrompt(null);
                  prompt.confirm();
                }}
                variant="primary"
              />
            </div>
          </section>
        </div>
      ) : null}

      {uninstallPrompt ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t("workshop.manager.uninstallTitle")}
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4 backdrop-blur-sm"
        >
          <section className="panel-section w-full max-w-lg rounded-[28px] p-5 shadow-2xl" style={{ background: "var(--surface-panel-strong)" }}>
            <div className="flex items-start justify-between gap-3">
              <h2 className="text-xl font-semibold tracking-tight text-slate-900 dark:text-slate-50">
                {t("workshop.manager.uninstallTitle")}
              </h2>
              <CloseButton label={t("common_close")} onClick={() => setUninstallPrompt(null)} />
            </div>
            <p className="mt-2 text-sm leading-6 text-slate-600 dark:text-slate-300">
              {t("workshop.manager.uninstallDescription")}
            </p>
            <label className="mt-5 flex items-start gap-3 rounded-2xl border border-[color:var(--surface-outline)] p-3 text-sm text-slate-700 dark:text-slate-200">
              <input
                type="checkbox"
                checked={uninstallPrompt.deleteProjects}
                onChange={(event) =>
                  setUninstallPrompt({
                    ...uninstallPrompt,
                    deleteProjects: event.target.checked,
                  })
                }
                className="mt-0.5 h-4 w-4"
              />
              <span>{t("workshop.manager.deleteProjects")}</span>
            </label>
            {moduleHasBackend(uninstallPrompt.module) ? (
              <>
                <label className="mt-3 flex items-start gap-3 rounded-2xl border border-[color:var(--surface-outline)] p-3 text-sm text-slate-700 dark:text-slate-200">
                  <input
                    type="checkbox"
                    checked={uninstallPrompt.deleteTaskData}
                    onChange={(event) =>
                      setUninstallPrompt({
                        ...uninstallPrompt,
                        deleteTaskData: event.target.checked,
                      })
                    }
                    className="mt-0.5 h-4 w-4"
                  />
                  <span>{t("workshop.manager.deleteTaskData")}</span>
                </label>
                <label className="mt-3 flex items-start gap-3 rounded-2xl border border-[color:var(--surface-outline)] p-3 text-sm text-slate-700 dark:text-slate-200">
                  <input
                    type="checkbox"
                    checked={uninstallPrompt.retainModels}
                    onChange={(event) =>
                      setUninstallPrompt({
                        ...uninstallPrompt,
                        retainModels: event.target.checked,
                      })
                    }
                    className="mt-0.5 h-4 w-4"
                  />
                  <span>{t("workshop.manager.retainModels")}</span>
                </label>
                <p className="mt-3 text-xs leading-5 text-slate-500 dark:text-slate-400">
                  {t("workshop.manager.uninstallBackendNote")}
                </p>
              </>
            ) : null}
            <div className="mt-5 flex justify-end gap-2">
              <Button
                label={t("workshop.manager.cancel")}
                variant="secondary"
                onClick={() => setUninstallPrompt(null)}
              />
              <Button
                label={t("workshop.manager.confirmUninstall")}
                onClick={() => void confirmUninstall()}
                tone="danger"
              />
            </div>
          </section>
        </div>
      ) : null}
    </div>
  );
}

export default WorkshopPanel;
