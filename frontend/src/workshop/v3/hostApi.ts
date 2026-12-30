import { workshopSerialCoordinator } from "../serial/serialBridge";
import type { SerialLeaseHandle } from "../serial/types";
import type { V3UiContribution } from "./registry";
import { workshopV3Registry } from "./registry";
import type { WorkflowProvider, WorkflowSnapshot } from "./workflowTypes";

export interface MaterialBackupRecord {
  readonly materialId: string;
  readonly backupKey: string;
  readonly savedAt: string;
  readonly data: Record<string, unknown>;
}

export interface V3HostSerialApi {
  connectDirect(options?: { baudRate?: number }): Promise<SerialLeaseHandle>;
  getActiveLeases(): readonly SerialLeaseHandle[];
  releaseAll(): Promise<void>;
}

type Side = "white" | "black";
export type BackingRef = Readonly<Record<Side, { id: string; revision: string }>>;
type Specimen = { thickness_mm: number; backing_slot?: Side; [key: string]: unknown };
type Lab = readonly [number, number, number];

export interface MeasurementJobOffer {
  job_id: string;
  kind: "backing_calibration" | "backing_pair_create" | "backing_remeasure" | "material_capture" | "recipe_validation";
  side?: Side;
  backing_ref?: BackingRef;
  material?: {
    name: string;
    source_id?: string;
    directory_name?: string;
    brand?: string;
    series?: string;
    material_type?: string;
  };
  /** Bottom layer first. */
  layers?: Array<{ material_id: string; revision_id: string; thickness_mm: number }>;
  substrate?: string | Record<string, unknown>;
  calibration_ref?: string;
}

export interface Measurement {
  schema: "lumina.measurement/v1";
  source_scope: string;
  op_id: string;
  captured_at: string;
  device: { model: string; transport: string; [key: string]: unknown };
  optics: {
    unit: "reflectance_ratio" | "transmittance_ratio";
    channel_kind: string;
    geometry: string;
    centres_nm?: readonly number[];
    illuminant?: string;
    observer?: string;
    response_curve_ref?: string;
    response_profile_id?: string;
    normalization?: string;
    measurement_mode?: string;
    illumination_mode?: string;
    [key: string]: unknown;
  };
  calibration_ref?: string;
  observations?: readonly {
    reflectance_ratio?: readonly number[];
    transmittance_ratio?: readonly number[];
    specimen?: Specimen;
    thickness_mm?: number;
    backing_side?: Side;
    sample_role?: "bare_white" | "bare_black" | "white_over_black" | "black_over_white"
      | "material_over_white" | "material_over_black" | "transmittance";
    [key: string]: unknown;
  }[];
  fitted?: { parameter_model?: string; color_space?: string; [key: string]: unknown };
  job_id?: string;
  kind?: MeasurementJobOffer["kind"] | "inbox";
  side?: Side;
  backing?: { thickness_mm: 3; [key: string]: unknown };
  backing_ref?: BackingRef;
  specimen?: Specimen;
  material?: { name: string; source_id?: string; directory_name?: string; [key: string]: unknown };
  /** Bottom layer first. */
  layers?: Readonly<MeasurementJobOffer["layers"]>;
  substrate?: string | Record<string, unknown>;
  measured_lab?: Lab;
  prediction?: {
    model_version: string;
    predicted_lab?: Lab;
    delta_e_method?: string;
    delta_e?: number;
    predicted_native?: readonly number[];
    native_residuals?: readonly number[];
  };
  [key: string]: unknown;
}

export interface BackingSnapshot {
  id: string;
  revision: string;
  side: Side;
  thickness_mm: 3;
  optics: Measurement["optics"];
  reflectance_ratio: readonly number[];
}

/** Acknowledge only stored and duplicate_stored. Keep conflicts for inspection and retry storage errors. */
export type MeasurementReceipt = {
  source_scope: string;
  op_id: string;
  payload_hash: string;
} & (
  | { status: "stored" | "duplicate_stored"; record_id: string; revision: string;
      target: NonNullable<Measurement["kind"]> | "raw_archived"; directory_name?: string;
      backup_key?: string; draft?: boolean; backing_ref?: BackingRef }
  | { status: "conflict"; record_id: string; conflict_id: string }
  | { status: "storage_error"; error: string }
);

export interface MeasurementRecord {
  receipt: Extract<MeasurementReceipt, { record_id: string }>;
  payload: Measurement;
}

export type BackingRow = BackingSnapshot & { draft: boolean; backing_ref: BackingRef | null };
export type MeasurementConflict = MeasurementRecord | {
  conflict_id: string; backing_snapshot: Record<Side, BackingSnapshot>;
};

export interface V3HostMaterialsApi {
  list(): Promise<readonly Record<string, unknown>[]>;
  /** Legacy plugin records only. Publish calibrated hardware data through submitMeasurement. */
  saveWithBackup(materialId: string, payload: Record<string, unknown>): Promise<{ backupKey: string | null }>;
  listBackups(materialId: string): Promise<readonly MaterialBackupRecord[]>;
  submitMeasurement(payload: Measurement): Promise<MeasurementReceipt>;
  listBackings(): Promise<readonly BackingRow[]>;
  listInbox(): Promise<readonly MeasurementRecord[]>;
  listRecipeValidations(): Promise<readonly MeasurementRecord[]>;
  listConflicts(): Promise<readonly MeasurementConflict[]>;
}

export interface V3HostOpticalApi {
  getModelVersion(): string;
  /** Input channels are 0–255 sRGB. Measurement reflectance ratios use a separate scale. */
  predictBatch(
    inputs: readonly { r: number; g: number; b: number }[],
    options?: { thicknessMm?: number },
  ): Promise<readonly { r: number; g: number; b: number }[]>;
}

export interface WorkshopHostUiContext {
  readonly theme: "light" | "dark";
  readonly locale: "zh" | "en";
  readonly language: "zh" | "en";
  readonly printerBed: { readonly width: number; readonly height: number; readonly name: string };
  readonly printerBedMm: { readonly width: number; readonly height: number };
  readonly artworkSnapshot: {
    readonly hasImage: boolean;
    readonly widthMm: number;
    readonly heightMm: number;
    readonly aspectRatio: number | null;
    readonly previewUrl: string | null;
    readonly fileName: string | null;
  } | null;
}

export interface V3HostUiApi {
  register(contribution: V3UiContribution): () => void;
  notify(level: "info" | "success" | "warning" | "error", message: string): void;
  getContext(): WorkshopHostUiContext;
  subscribeContext(listener: (context: WorkshopHostUiContext) => void): () => void;
}

export interface V3HostStorageApi {
  get<T = unknown>(key: string): Promise<T | null>;
  set(key: string, value: unknown): Promise<void>;
  delete(key: string): Promise<void>;
}

export interface V3HostWorkflowApi {
  snapshot(): WorkflowSnapshot;
  subscribe(listener: (snapshot: WorkflowSnapshot) => void): () => void;
  registerProvider(id: string, provider: WorkflowProvider): () => void;
}

export interface V3PluginHostApi {
  readonly apiVersion: string;
  readonly instanceKey: string;
  readonly moduleId: string;
  readonly version: string;
  readonly serial: V3HostSerialApi;
  readonly materials: V3HostMaterialsApi;
  readonly optical: V3HostOpticalApi;
  readonly ui: V3HostUiApi;
  readonly storage: V3HostStorageApi;
  readonly workflow?: V3HostWorkflowApi;
  createObjectUrl(blob: Blob): string;
}

export interface CreateV3HostApiOptions {
  instanceKey: string;
  moduleId: string;
  version: string;
  grantedCapabilities: ReadonlySet<string>;
  apiBaseUrl?: string;
  fetchImpl?: typeof fetch;
  getWorkflowSnapshot?: () => WorkflowSnapshot;
  subscribeWorkflowSnapshot?: (listener: (snapshot: WorkflowSnapshot) => void) => () => void;
  getUiContext?: () => WorkshopHostUiContext;
  subscribeUiContext?: (listener: (context: WorkshopHostUiContext) => void) => () => void;
  onNotify?: (level: "info" | "success" | "warning" | "error", message: string) => void;
}

export interface ManagedV3HostApi {
  api: V3PluginHostApi;
  hasCapability(capability: string): boolean;
  bindDesktopSerialOwner(ownerInstanceId: string): void;
  adoptSerialLease(lease: SerialLeaseHandle): void;
  releaseSerialLease(lease: SerialLeaseHandle): Promise<void>;
  revokePermissionsAndRegistrations(): void;
  closeResources(): Promise<void>;
  revokeAndCleanup(): Promise<void>;
}

export const MAX_OPTICAL_REFLECTANCE = 2.5;

function validateMaterialPayload(payload: Record<string, unknown>): void {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new Error("Material payload must be a JSON object");
  }
  if (typeof payload.name !== "string" || payload.name.trim().length === 0) {
    throw new Error("Material payload requires a non-empty name");
  }
  if (payload.reflectance !== undefined) {
    if (!Array.isArray(payload.reflectance)) {
      throw new Error("Material reflectance must be an array");
    }
    for (const val of payload.reflectance) {
      if (typeof val !== "number" || !Number.isFinite(val) || val < 0 || val > MAX_OPTICAL_REFLECTANCE) {
        throw new Error(`Material reflectance entries must be finite numbers in [0, ${MAX_OPTICAL_REFLECTANCE}]`);
      }
      // Values in (1.0, 2.5] (fluorescence / super-white) are preserved and never clamped.
    }
  }
}

const DEFAULT_HOST_UI_CONTEXT: WorkshopHostUiContext = Object.freeze({
  theme: "light",
  locale: "zh",
  language: "zh",
  printerBed: Object.freeze({ width: 256, height: 256, name: "256×256 mm" }),
  printerBedMm: Object.freeze({ width: 256, height: 256 }),
  artworkSnapshot: null,
});

export function hostUiContextEqual(a: WorkshopHostUiContext, b: WorkshopHostUiContext): boolean {
  if (a === b) return true;
  if (
    a.theme !== b.theme || a.locale !== b.locale || a.language !== b.language
    || a.printerBed.width !== b.printerBed.width || a.printerBed.height !== b.printerBed.height
    || a.printerBed.name !== b.printerBed.name
    || a.printerBedMm.width !== b.printerBedMm.width || a.printerBedMm.height !== b.printerBedMm.height
  ) return false;
  const aa = a.artworkSnapshot;
  const ba = b.artworkSnapshot;
  if (aa === ba) return true;
  if (!aa || !ba) return false;
  return aa.hasImage === ba.hasImage && aa.widthMm === ba.widthMm && aa.heightMm === ba.heightMm
    && aa.aspectRatio === ba.aspectRatio && aa.previewUrl === ba.previewUrl && aa.fileName === ba.fileName;
}

export function createV3HostApi(options: CreateV3HostApiOptions): ManagedV3HostApi {
  const { instanceKey, moduleId, version, grantedCapabilities } = options;
  const apiBase = (options.apiBaseUrl ?? "/api/workshop/v1").replace(/\/+$/, "");
  const doFetch = options.fetchImpl ?? (typeof fetch === "function" ? fetch.bind(globalThis) : null);

  let revoked = false;
  let opticalModelVersion = "kubelka-munk-two-flux-v1";
  let boundDesktopSerialOwnerId: string | null = null;
  const activeLeases = new Set<SerialLeaseHandle>();
  const objectUrls = new Set<string>();
  const unsubscribers = new Set<() => void>();

  const assertActive = (requiredCapability?: string) => {
    if (revoked) {
      throw new Error(`Workshop v3 host API revoked for ${instanceKey}`);
    }
    if (requiredCapability && !grantedCapabilities.has(requiredCapability)) {
      throw new Error(`Capability "${requiredCapability}" not granted to ${moduleId}`);
    }
  };

  const requireFetch = (): typeof fetch => {
    if (!doFetch) {
      throw new Error("Host persistence/optical HTTP transport is unavailable");
    }
    return doFetch;
  };

  const effectiveSerialOwnerId = (): string => boundDesktopSerialOwnerId ?? instanceKey;

  const serialApi: V3HostSerialApi = {
    async connectDirect(connectOptions) {
      assertActive("serial");
      const ownerId = effectiveSerialOwnerId();
      const res = await workshopSerialCoordinator.connectDirect(ownerId, connectOptions);
      if (res.status !== "connected") {
        throw new Error(res.status === "cancelled" ? "user_cancelled" : res.error);
      }
      // Re-check revocation & ownership AFTER async port selection resolves!
      if (revoked || !grantedCapabilities.has("serial") || res.lease.ownerInstanceId !== ownerId) {
        await res.lease.close().catch(() => {});
        throw new Error(`Workshop v3 host API revoked for ${instanceKey}`);
      }
      activeLeases.add(res.lease);
      return res.lease;
    },
    getActiveLeases() {
      assertActive("serial");
      return Array.from(activeLeases);
    },
    async releaseAll() {
      const toClose = Array.from(activeLeases);
      activeLeases.clear();
      await Promise.all(toClose.map((l) => l.close().catch(() => {})));
      if (boundDesktopSerialOwnerId) {
        await workshopSerialCoordinator.releaseOwnerLeases(boundDesktopSerialOwnerId);
      }
      await workshopSerialCoordinator.releaseOwnerLeases(instanceKey);
    },
  };

  const matchesPluginScope = (scope: string): boolean =>
    scope === moduleId || scope.startsWith(`${moduleId}:`);

  const readMeasurements = async <T,>(path: string, field = "records", scoped = true): Promise<readonly T[]> => {
    assertActive("materials");
    const query = scoped ? `?source_scope_prefix=${encodeURIComponent(moduleId)}` : "";
    const response = await requireFetch()(`${apiBase}/v3/${path}${query}`, { method: "GET" });
    assertActive("materials");
    if (!response.ok) throw new Error(`Failed to list ${path} (${response.status})`);
    const data = await response.json();
    assertActive("materials");
    if (!Array.isArray(data[field])) throw new Error(`Invalid ${path} response`);
    return data[field];
  };

  const nonEmptyString = (val: unknown): val is string =>
    typeof val === "string" && val.trim().length > 0;

  const materialsApi: V3HostMaterialsApi = {
    async submitMeasurement(payload) {
      assertActive("materials");
      if (!matchesPluginScope(payload.source_scope)) {
        throw new Error(`Measurement source_scope must belong to ${moduleId}`);
      }
      const sanitized = { ...payload };
      delete sanitized.allow_source_override;
      const response = await requireFetch()(`${apiBase}/v3/measurements`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(sanitized),
      });
      assertActive("materials");
      const raw = (await response.json().catch(() => null)) as (MeasurementReceipt & { detail?: unknown }) | null;
      assertActive("materials");
      if (
        raw
        && raw.source_scope === payload.source_scope
        && raw.op_id === payload.op_id
        && nonEmptyString(raw.payload_hash)
        && (
          (response.ok && (raw.status === "stored" || raw.status === "duplicate_stored")
            && nonEmptyString(raw.record_id) && nonEmptyString(raw.revision))
          || (response.status === 409 && raw.status === "conflict"
            && nonEmptyString(raw.record_id) && nonEmptyString(raw.conflict_id))
          || (response.status === 503 && raw.status === "storage_error" && nonEmptyString(raw.error))
        )
      ) return raw;
      const detail = raw && "detail" in raw && raw.detail !== undefined
        ? `: ${typeof raw.detail === "string" ? raw.detail : JSON.stringify(raw.detail)}`
        : "";
      throw new Error(`Measurement submission failed (${response.status})${detail}`);
    },
    listBackings: () => readMeasurements("backings", "backings", false),
    listInbox: () => readMeasurements("measurements/inbox"),
    listRecipeValidations: () => readMeasurements("recipe-validations"),
    listConflicts: () => readMeasurements("measurements/conflicts"),
    async list() {
      assertActive("materials");
      const resp = await requireFetch()(`${apiBase}/v3/materials`, { method: "GET" });
      if (!resp.ok) {
        throw new Error(`Failed to list materials (${resp.status})`);
      }
      const data = (await resp.json()) as { materials?: Record<string, unknown>[] };
      return Array.isArray(data.materials) ? data.materials : [];
    },
    async saveWithBackup(materialId, payload) {
      assertActive("materials");
      if (!/^[a-zA-Z0-9._-]{1,96}$/.test(materialId)) {
        throw new Error("Invalid materialId");
      }
      validateMaterialPayload(payload);
      const resp = await requireFetch()(
        `${apiBase}/v3/materials/${encodeURIComponent(materialId)}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
      );
      if (!resp.ok) {
        throw new Error(`Failed to save material ${materialId} (${resp.status})`);
      }
      const data = (await resp.json()) as { backupKey?: string | null };
      return { backupKey: data.backupKey ?? null };
    },
    async listBackups(materialId) {
      assertActive("materials");
      if (materialId.split("/").some(part => !part || part === "." || part === "..")) {
        throw new Error("Invalid materialId");
      }
      const encodedId = materialId.split("/").map(encodeURIComponent).join("/");
      const resp = await requireFetch()(
        `${apiBase}/v3/materials/${encodedId}/backups`,
        { method: "GET" },
      );
      if (!resp.ok) {
        throw new Error(`Failed to list material backups (${resp.status})`);
      }
      const data = (await resp.json()) as { backups?: MaterialBackupRecord[] };
      return Array.isArray(data.backups) ? data.backups : [];
    },
  };

  const opticalApi: V3HostOpticalApi = {
    getModelVersion() {
      assertActive("optical");
      return opticalModelVersion;
    },
    async predictBatch(inputs, predictOptions) {
      assertActive("optical");
      const resp = await requireFetch()(`${apiBase}/v3/optical/predict`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          inputs,
          thicknessMm: predictOptions?.thicknessMm ?? 0.4,
        }),
      });
      if (!resp.ok) {
        throw new Error(`Optical prediction failed (${resp.status})`);
      }
      const data = (await resp.json()) as {
        modelVersion?: string;
        predictions?: { r: number; g: number; b: number }[];
      };
      if (typeof data.modelVersion === "string" && data.modelVersion) {
        opticalModelVersion = data.modelVersion;
      }
      if (!Array.isArray(data.predictions)) {
        throw new Error("Invalid optical prediction response");
      }
      return data.predictions;
    },
  };

  const uiApi: V3HostUiApi = {
    register(contribution) {
      assertActive("ui");
      const unreg = workshopV3Registry.registerContribution(
        instanceKey,
        moduleId,
        version,
        contribution,
      );
      unsubscribers.add(unreg);
      return () => {
        unreg();
        unsubscribers.delete(unreg);
      };
    },
    notify(level, message) {
      assertActive("ui");
      options.onNotify?.(level, String(message).slice(0, 240));
    },
    getContext() {
      assertActive("ui");
      return options.getUiContext ? options.getUiContext() : DEFAULT_HOST_UI_CONTEXT;
    },
    subscribeContext(listener) {
      assertActive("ui");
      if (!options.subscribeUiContext) return () => {};
      let lastContext = options.getUiContext ? options.getUiContext() : DEFAULT_HOST_UI_CONTEXT;
      let active = true;
      const unsub = options.subscribeUiContext((nextContext) => {
        if (!active || revoked) return;
        if (hostUiContextEqual(lastContext, nextContext)) return;
        lastContext = nextContext;
        listener(nextContext);
      });
      const cleanup = () => {
        if (!active) return;
        active = false;
        unsub();
        unsubscribers.delete(cleanup);
      };
      unsubscribers.add(cleanup);
      return cleanup;
    },
  };

  const storageApi: V3HostStorageApi = {
    async get<T = unknown>(key: string): Promise<T | null> {
      assertActive("storage");
      const resp = await requireFetch()(
        `${apiBase}/v3/storage/${encodeURIComponent(moduleId)}/${encodeURIComponent(key)}`,
        { method: "GET" },
      );
      if (!resp.ok) {
        throw new Error(`Storage read failed (${resp.status})`);
      }
      const data = (await resp.json()) as { value?: T | null };
      return data.value === undefined ? null : (data.value as T | null);
    },
    async set(key: string, value: unknown): Promise<void> {
      assertActive("storage");
      const resp = await requireFetch()(
        `${apiBase}/v3/storage/${encodeURIComponent(moduleId)}/${encodeURIComponent(key)}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ value }),
        },
      );
      if (!resp.ok) {
        throw new Error(`Storage write failed (${resp.status})`);
      }
    },
    async delete(key: string): Promise<void> {
      assertActive("storage");
      const resp = await requireFetch()(
        `${apiBase}/v3/storage/${encodeURIComponent(moduleId)}/${encodeURIComponent(key)}`,
        { method: "DELETE" },
      );
      if (!resp.ok) {
        throw new Error(`Storage delete failed (${resp.status})`);
      }
    },
  };

  let workflowApi: V3HostWorkflowApi | undefined;
  if (grantedCapabilities.has("workflow/1") && options.getWorkflowSnapshot) {
    const getSnap = options.getWorkflowSnapshot;
    const subSnap = options.subscribeWorkflowSnapshot;
    workflowApi = {
      snapshot() {
        assertActive("workflow/1");
        return getSnap();
      },
      subscribe(listener) {
        assertActive("workflow/1");
        if (!subSnap) return () => {};
        const unsub = subSnap((snap) => {
          if (!revoked) listener(snap);
        });
        unsubscribers.add(unsub);
        return () => {
          unsub();
          unsubscribers.delete(unsub);
        };
      },
      registerProvider(id, provider) {
        assertActive("workflow/1");
        const normalized: WorkflowProvider = { ...provider, id };
        const unreg = workshopV3Registry.registerWorkflowProvider(
          instanceKey,
          moduleId,
          version,
          normalized,
        );
        unsubscribers.add(unreg);
        return () => {
          unreg();
          unsubscribers.delete(unreg);
        };
      },
    };
  }

  const api: V3PluginHostApi = Object.freeze({
    apiVersion: "1.0.0",
    instanceKey,
    moduleId,
    version,
    serial: Object.freeze(serialApi),
    materials: Object.freeze(materialsApi),
    optical: Object.freeze(opticalApi),
    ui: Object.freeze(uiApi),
    storage: Object.freeze(storageApi),
    ...(workflowApi ? { workflow: Object.freeze(workflowApi) } : {}),
    createObjectUrl(blob: Blob) {
      assertActive();
      const url = URL.createObjectURL(blob);
      objectUrls.add(url);
      return url;
    },
  });

  const revokePermissionsAndRegistrations = () => {
    if (revoked) return;
    revoked = true;
    workshopV3Registry.revokeInstance(instanceKey);
    for (const unsub of Array.from(unsubscribers)) {
      try {
        unsub();
      } catch {
        // Best-effort cleanup.
      }
    }
    unsubscribers.clear();
  };

  const closeResources = async () => {
    const leases = Array.from(activeLeases);
    activeLeases.clear();
    await Promise.all(leases.map((lease) => lease.close().catch(() => {})));
    const desktopOwner = boundDesktopSerialOwnerId;
    boundDesktopSerialOwnerId = null;
    if (desktopOwner) {
      await workshopSerialCoordinator.releaseOwner(desktopOwner);
      const desktopBridge =
        typeof window !== "undefined"
          ? (window as unknown as {
              luminaDesktop?: {
                workshopSerial?: {
                  revokeOwner?: (ownerInstanceId: string) => Promise<unknown> | unknown;
                };
              };
            }).luminaDesktop?.workshopSerial
          : undefined;
      if (desktopBridge?.revokeOwner) {
        await Promise.resolve(desktopBridge.revokeOwner(desktopOwner)).catch(() => {});
      }
    }
    await workshopSerialCoordinator.releaseOwner(instanceKey);

    for (const url of Array.from(objectUrls)) {
      try {
        URL.revokeObjectURL(url);
      } catch {
        // Ignore already revoked URLs.
      }
    }
    objectUrls.clear();
  };

  return {
    api,
    hasCapability(capability: string): boolean {
      return !revoked && grantedCapabilities.has(capability);
    },
    bindDesktopSerialOwner(ownerInstanceId: string): void {
      if (revoked) return;
      boundDesktopSerialOwnerId = ownerInstanceId;
    },
    adoptSerialLease(lease: SerialLeaseHandle) {
      const ownerMatches =
        lease.ownerInstanceId === instanceKey
        || (boundDesktopSerialOwnerId !== null && lease.ownerInstanceId === boundDesktopSerialOwnerId);
      if (revoked || !grantedCapabilities.has("serial") || !ownerMatches) {
        void lease.close();
        throw new Error(
          !grantedCapabilities.has("serial")
            ? `Capability "serial" not granted to ${moduleId}`
            : !ownerMatches
              ? `Serial lease owner mismatch for ${instanceKey}`
              : `Cannot adopt lease into revoked instance ${instanceKey}`,
        );
      }
      activeLeases.add(lease);
    },
    async releaseSerialLease(lease: SerialLeaseHandle) {
      activeLeases.delete(lease);
      await lease.close().catch(() => {});
    },
    revokePermissionsAndRegistrations,
    closeResources,
    async revokeAndCleanup() {
      revokePermissionsAndRegistrations();
      await closeResources();
    },
  };
}
