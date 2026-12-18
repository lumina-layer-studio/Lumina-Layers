import type { SerialLeaseHandle } from "../serial/types";
import { createV3HostApi, type ManagedV3HostApi, type V3PluginHostApi } from "./hostApi";
import type { V3ContributionSlot } from "./registry";
import type { WorkflowSnapshot } from "./workflowTypes";

export interface V3PluginManifest {
  manifestVersion: 3;
  id: string;
  version: string;
  entry: string;
  nativeApi: { min: string; maxExclusive: string };
  requiredCapabilities?: readonly string[];
  optionalCapabilities?: readonly string[];
  source: "registry" | "local-dev" | "builtin";
  localDevId?: string;
}

export interface V3PluginModuleExports {
  activate(host: V3PluginHostApi, signal: AbortSignal): Promise<void> | void;
  mount?(
    slot: V3ContributionSlot,
    container: HTMLElement,
    toolbar?: HTMLElement | null,
  ): (() => void) | void;
  onSerialLease?(lease: SerialLeaseHandle): Promise<void> | void;
  dispose?(): Promise<void> | void;
}

interface ActivePluginInstance {
  readonly instanceKey: string;
  readonly manifest: V3PluginManifest;
  readonly exports: V3PluginModuleExports;
  readonly managedHost: ManagedV3HostApi;
  readonly abortController: AbortController;
  readonly activeMounts: Map<string, () => void>;
  disposed: boolean;
}

const HOST_NATIVE_API_VERSION = "1.0.0";
const SUPPORTED_CAPABILITIES = new Set([
  "serial",
  "materials",
  "optical",
  "ui",
  "storage",
  "workflow/1",
]);

function parseSemver(v: string): [number, number, number] {
  const parts = v.split("-")[0].split(".").map((n) => Number.parseInt(n, 10));
  if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) {
    throw new Error(`Invalid SemVer: ${v}`);
  }
  return [parts[0], parts[1], parts[2]];
}

function compareSemver(a: string, b: string): number {
  const [a0, a1, a2] = parseSemver(a);
  const [b0, b1, b2] = parseSemver(b);
  if (a0 !== b0) return a0 - b0;
  if (a1 !== b1) return a1 - b1;
  return a2 - b2;
}

export function isNativeApiCompatible(
  range: { min: string; maxExclusive: string },
  hostVersion = HOST_NATIVE_API_VERSION,
): boolean {
  return (
    compareSemver(hostVersion, range.min) >= 0
    && compareSemver(hostVersion, range.maxExclusive) < 0
  );
}

/**
 * Desandboxed Workshop v3 native ES module runtime.
 * - Two-layer lifecycle: `activate(host, signal)` owns connections/state;
 *   `mount(slot, container, toolbar)` renders views and can unmount/remount on tab switches
 *   without dropping serial leases or background state.
 * - Idempotent `dispose()` revokes registrations & permissions first, aborts tasks,
 *   calls plugin `dispose()`, and releases leases & object URLs.
 */
export class WorkshopV3Runtime {
  private generation = 0;
  private readonly instances = new Map<string, ActivePluginInstance>();
  private readonly builtinModules = new Map<string, V3PluginModuleExports>();
  private workflowSnapshotProvider: (() => WorkflowSnapshot) | null = null;
  private workflowSnapshotSubscriber: ((listener: (snapshot: WorkflowSnapshot) => void) => () => void) | null = null;

  configureWorkflowBridge(
    getSnapshot: () => WorkflowSnapshot,
    subscribe: (listener: (snapshot: WorkflowSnapshot) => void) => () => void,
  ): void {
    this.workflowSnapshotProvider = getSnapshot;
    this.workflowSnapshotSubscriber = subscribe;
  }

  registerBuiltinModule(moduleId: string, exports: V3PluginModuleExports): void {
    this.builtinModules.set(moduleId, exports);
  }

  getActiveInstance(moduleId: string): { instanceKey: string; manifest: V3PluginManifest } | null {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) return null;
    return { instanceKey: inst.instanceKey, manifest: inst.manifest };
  }

  async activate(
    manifest: V3PluginManifest,
    options: {
      moduleLoader?: (url: string) => Promise<V3PluginModuleExports>;
      onNotify?: (level: "info" | "success" | "warning" | "error", message: string) => void;
    } = {},
  ): Promise<string> {
    if (manifest.manifestVersion !== 3) {
      throw new Error(`Unsupported manifestVersion for v3 runtime: ${manifest.manifestVersion}`);
    }
    if (!isNativeApiCompatible(manifest.nativeApi)) {
      throw new Error(
        `Plugin ${manifest.id}@${manifest.version} requires nativeApi [${manifest.nativeApi.min}, ${manifest.nativeApi.maxExclusive})`,
      );
    }

    const required = manifest.requiredCapabilities ?? [];
    const unknown = required.filter((cap) => !SUPPORTED_CAPABILITIES.has(cap));
    if (unknown.length > 0) {
      throw new Error(`Unsupported required capabilities: ${unknown.join(", ")}`);
    }

    // If an older instance of this module is active (e.g. hot-reload or version change), dispose it cleanly first.
    if (this.instances.has(manifest.id)) {
      await this.dispose(manifest.id);
    }

    this.generation += 1;
    const instanceKey = `${manifest.source}:${manifest.id}@${manifest.version}#g${this.generation}`;

    const exports = await this.loadModuleExports(manifest, options.moduleLoader);
    if (typeof exports.activate !== "function") {
      throw new Error(`Workshop v3 module ${manifest.id} does not export activate(host, signal)`);
    }

    const granted = new Set<string>([
      ...required,
      ...(manifest.optionalCapabilities ?? []).filter((cap) => SUPPORTED_CAPABILITIES.has(cap)),
    ]);

    const abortController = new AbortController();
    const managedHost = createV3HostApi({
      instanceKey,
      moduleId: manifest.id,
      version: manifest.version,
      grantedCapabilities: granted,
      getWorkflowSnapshot: this.workflowSnapshotProvider ?? undefined,
      subscribeWorkflowSnapshot: this.workflowSnapshotSubscriber ?? undefined,
      onNotify: options.onNotify,
    });

    const instance: ActivePluginInstance = {
      instanceKey,
      manifest,
      exports,
      managedHost,
      abortController,
      activeMounts: new Map(),
      disposed: false,
    };
    this.instances.set(manifest.id, instance);

    try {
      await exports.activate(managedHost.api, abortController.signal);
    } catch (err) {
      await this.dispose(manifest.id);
      throw err;
    }

    return instanceKey;
  }

  mount(
    moduleId: string,
    slot: V3ContributionSlot,
    container: HTMLElement,
    toolbar?: HTMLElement | null,
  ): () => void {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) {
      throw new Error(`Workshop v3 plugin ${moduleId} is not active`);
    }
    const mountKey = `${slot}:${Math.random().toString(36).slice(2, 8)}`;
    const cleanup = inst.exports.mount?.(slot, container, toolbar);
    const unmount = () => {
      if (!inst.activeMounts.has(mountKey)) return;
      inst.activeMounts.delete(mountKey);
      try {
        cleanup?.();
      } catch {
        // Isolate plugin unmount errors.
      }
    };
    inst.activeMounts.set(mountKey, unmount);
    return unmount;
  }

  async attachSerialLease(moduleId: string, lease: SerialLeaseHandle): Promise<void> {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) {
      await lease.close();
      throw new Error(`Workshop v3 plugin ${moduleId} is not active`);
    }
    inst.managedHost.adoptSerialLease(lease);
    await inst.exports.onSerialLease?.(lease);
  }

  /**
   * Idempotent teardown: revokes registrations & permissions first, aborts tasks,
   * unmounts any live views, calls plugin `dispose()`, and releases serial leases & URLs.
   */
  async dispose(moduleId: string): Promise<void> {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) return;
    inst.disposed = true;
    this.instances.delete(moduleId);

    // Unmount all views first
    for (const unmount of Array.from(inst.activeMounts.values())) {
      unmount();
    }
    inst.activeMounts.clear();

    // Revoke registrations & permissions, abort tasks, then run plugin dispose
    inst.abortController.abort();
    await inst.managedHost.revokeAndCleanup();
    try {
      await inst.exports.dispose?.();
    } catch {
      // Plugin dispose errors must not break host teardown.
    }
  }

  async disposeAll(): Promise<void> {
    const ids = Array.from(this.instances.keys());
    await Promise.all(ids.map((id) => this.dispose(id)));
  }

  private async loadModuleExports(
    manifest: V3PluginManifest,
    customLoader?: (url: string) => Promise<V3PluginModuleExports>,
  ): Promise<V3PluginModuleExports> {
    if (manifest.source === "builtin") {
      const builtin = this.builtinModules.get(manifest.id);
      if (!builtin) throw new Error(`Unknown built-in Workshop v3 plugin: ${manifest.id}`);
      return builtin;
    }

    const entryPath = manifest.entry.replace(/^\/+/, "");
    const url =
      manifest.source === "local-dev"
        ? `/api/workshop/v1/v3/local-dev/${encodeURIComponent(manifest.localDevId || manifest.id)}/assets/${entryPath}?t=${Date.now()}`
        : `/api/workshop/v1/v3/modules/${encodeURIComponent(manifest.id)}/${encodeURIComponent(manifest.version)}/assets/${entryPath}`;

    if (customLoader) {
      return customLoader(url);
    }
    return (await import(/* @vite-ignore */ url)) as V3PluginModuleExports;
  }
}

export const workshopV3Runtime = new WorkshopV3Runtime();
