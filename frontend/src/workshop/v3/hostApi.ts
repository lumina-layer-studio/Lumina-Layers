import { workshopSerialCoordinator } from "../serial/serialBridge";
import type { SerialLeaseHandle } from "../serial/types";
import type { V3UiContribution } from "./registry";
import { workshopV3Registry } from "./registry";
import type { WorkflowProvider, WorkflowSnapshot } from "./workflowTypes";

export interface MaterialBackupRecord {
  readonly materialId: string;
  readonly savedAt: string;
  readonly data: Record<string, unknown>;
}

export interface V3HostSerialApi {
  connectDirect(options?: { baudRate?: number }): Promise<SerialLeaseHandle>;
  getActiveLeases(): readonly SerialLeaseHandle[];
  releaseAll(): Promise<void>;
}

export interface V3HostMaterialsApi {
  list(): Promise<readonly Record<string, unknown>[]>;
  saveWithBackup(materialId: string, payload: Record<string, unknown>): Promise<{ backupKey: string }>;
  listBackups(materialId: string): readonly MaterialBackupRecord[];
}

export interface V3HostOpticalApi {
  getModelVersion(): string;
  predictBatch(inputs: readonly { r: number; g: number; b: number }[]): Promise<readonly { r: number; g: number; b: number }[]>;
}

export interface V3HostUiApi {
  register(contribution: V3UiContribution): () => void;
  notify(level: "info" | "success" | "warning" | "error", message: string): void;
}

export interface V3HostStorageApi {
  get<T = unknown>(key: string): T | null;
  set(key: string, value: unknown): void;
  delete(key: string): void;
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
  getWorkflowSnapshot?: () => WorkflowSnapshot;
  subscribeWorkflowSnapshot?: (listener: (snapshot: WorkflowSnapshot) => void) => () => void;
  onNotify?: (level: "info" | "success" | "warning" | "error", message: string) => void;
}

export interface ManagedV3HostApi {
  api: V3PluginHostApi;
  adoptSerialLease(lease: SerialLeaseHandle): void;
  revokeAndCleanup(): Promise<void>;
}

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
      if (typeof val !== "number" || !Number.isFinite(val) || val < 0) {
        throw new Error("Material reflectance entries must be finite non-negative numbers");
      }
      // Note: values > 1.0 (fluorescence) are explicitly preserved and NEVER clamped!
    }
  }
}

export function createV3HostApi(options: CreateV3HostApiOptions): ManagedV3HostApi {
  const { instanceKey, moduleId, version, grantedCapabilities } = options;
  let revoked = false;
  const activeLeases = new Set<SerialLeaseHandle>();
  const objectUrls = new Set<string>();
  const unsubscribers = new Set<() => void>();
  const storageMap = new Map<string, string>();
  const materialStore = new Map<string, Record<string, unknown>>();
  const historyStore = new Map<string, MaterialBackupRecord[]>();

  const assertActive = (requiredCapability?: string) => {
    if (revoked) {
      throw new Error(`Workshop v3 host API revoked for ${instanceKey}`);
    }
    if (requiredCapability && !grantedCapabilities.has(requiredCapability)) {
      throw new Error(`Capability "${requiredCapability}" not granted to ${moduleId}`);
    }
  };

  const serialApi: V3HostSerialApi = {
    async connectDirect(connectOptions) {
      assertActive("serial");
      const res = await workshopSerialCoordinator.connectDirect(instanceKey, connectOptions);
      if (res.status !== "connected") {
        throw new Error(res.status === "cancelled" ? "user_cancelled" : res.error);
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
      await workshopSerialCoordinator.releaseOwner(instanceKey);
    },
  };

  const materialsApi: V3HostMaterialsApi = {
    async list() {
      assertActive("materials");
      return Array.from(materialStore.values()).map((item) => ({ ...item }));
    },
    async saveWithBackup(materialId, payload) {
      assertActive("materials");
      if (!/^[a-zA-Z0-9._-]{1,96}$/.test(materialId)) {
        throw new Error("Invalid materialId");
      }
      validateMaterialPayload(payload);
      const existing = materialStore.get(materialId);
      const timestamp = new Date().toISOString();
      const backupKey = `.history/${materialId}/${timestamp}.json`;
      if (existing) {
        const list = historyStore.get(materialId) ?? [];
        list.push({ materialId, savedAt: timestamp, data: structuredClone(existing) });
        historyStore.set(materialId, list);
      }
      materialStore.set(materialId, structuredClone(payload));
      return { backupKey };
    },
    listBackups(materialId) {
      assertActive("materials");
      return historyStore.get(materialId) ?? [];
    },
  };

  const opticalApi: V3HostOpticalApi = {
    getModelVersion() {
      assertActive("optical");
      return "kubelka-munk-v1";
    },
    async predictBatch(inputs) {
      assertActive("optical");
      return inputs.map((rgb) => ({
        r: Math.max(0, Math.min(255, Math.round(rgb.r))),
        g: Math.max(0, Math.min(255, Math.round(rgb.g))),
        b: Math.max(0, Math.min(255, Math.round(rgb.b))),
      }));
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
  };

  const storageApi: V3HostStorageApi = {
    get<T = unknown>(key: string): T | null {
      assertActive("storage");
      const raw = storageMap.get(key);
      if (raw === undefined) return null;
      return JSON.parse(raw) as T;
    },
    set(key: string, value: unknown) {
      assertActive("storage");
      storageMap.set(key, JSON.stringify(value));
    },
    delete(key: string) {
      assertActive("storage");
      storageMap.delete(key);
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

  return {
    api,
    adoptSerialLease(lease: SerialLeaseHandle) {
      if (revoked) {
        void lease.close();
        throw new Error(`Cannot adopt lease into revoked instance ${instanceKey}`);
      }
      activeLeases.add(lease);
    },
    async revokeAndCleanup() {
      if (revoked) return;
      revoked = true;
      // 1. Revoke all UI & workflow registrations and permissions FIRST
      workshopV3Registry.revokeInstance(instanceKey);
      for (const unsub of Array.from(unsubscribers)) {
        try {
          unsub();
        } catch {
          // Best-effort cleanup.
        }
      }
      unsubscribers.clear();

      // 2. Release all serial leases owned by this instance
      const leases = Array.from(activeLeases);
      activeLeases.clear();
      await Promise.all(leases.map((lease) => lease.close().catch(() => {})));
      await workshopSerialCoordinator.releaseOwner(instanceKey);

      // 3. Revoke any Object URLs created by this instance
      for (const url of Array.from(objectUrls)) {
        try {
          URL.revokeObjectURL(url);
        } catch {
          // Ignore already revoked URLs.
        }
      }
      objectUrls.clear();
    },
  };
}
